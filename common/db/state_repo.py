"""玩家状态表实例数据层。

状态表是玩家基于「状态表模板」（entity_types.kind='status'）创建的实例，
与角色卡共用 records 表：

- ``entity_type_id`` 指向状态表模板；
- ``name`` 为状态表名（默认等于模板名），同一 owner 内唯一、跨用户可重名；
- ``owner_hash`` 标识归属玩家；
- ``data`` 为与角色卡同构的嵌套 JSON（目录=dict，字段=叶子）。

字段值形态：

- 未填写：``None``；
- 标量：int / float / str（「修改状态」整体覆盖）；
- 普通多值：``list[str]``（「新增状态」逗号/批量追加，渲染用顿号连接）；
- 命名描述块：``list[{"name": str, "desc": str}]``（``[值名]`` + 描述）。

关联字段（bind_type=direct/computed）仅在新建状态表时从玩家角色卡快照求值
一次，之后对玩家只读；模板外由「新增状态」临时创建的字段一律为 str。
"""

import asyncio
import json
from datetime import datetime

from plugins.robot_middleware.calc_parser import (
    BinOpNode,
    ConstNode,
    RefNode,
    load_ast,
)
from plugins.robot_middleware.path_locator import (
    FieldPathError,
    _match_key,
    locate_field,
)
from plugins.robot_middleware.state_value_parser import (
    AppendItem,
    parse_append_text,
    parse_delete_names,
)
from plugins.robot_middleware.template_parser import normalize_field_label
from plugins.robot_middleware.value_coerce import (
    ValueTypeError,
    coerce_value,
    format_value,
)
from .manager import group_connection


class StateTableError(Exception):
    """状态表实例业务异常，消息可直接回复用户。"""


# ---------------------------------------------------------------------------
# 模板结构与角色卡取值
# ---------------------------------------------------------------------------

def _load_status_template(conn, name: str) -> tuple[int, dict]:
    row = conn.execute(
        "SELECT id FROM entity_types WHERE type_key=? AND kind='status'",
        (name,),
    ).fetchone()
    if not row:
        raise StateTableError(f"状态表模板“{name}”不存在")
    entity_type_id = row[0]

    rows = conn.execute(
        "SELECT id, parent_id, label, field_type, value_type, "
        "bind_type, bind_ast, sort_order "
        "FROM field_defs WHERE entity_type_id=? ORDER BY sort_order",
        (entity_type_id,),
    ).fetchall()
    nodes = {
        r[0]: {
            "parent_id": r[1],
            "label": r[2],
            "field_type": r[3],
            "value_type": r[4],
            "bind_type": r[5],
            "bind_ast": r[6],
            "sort_order": r[7],
        }
        for r in rows
    }
    return entity_type_id, nodes


def _load_owner_cards(conn, owner_hash: str) -> dict[str, dict]:
    """读取该玩家全部角色卡数据，按角色卡模板 type_key 索引。"""
    rows = conn.execute(
        "SELECT et.type_key, r.data FROM records r "
        "JOIN entity_types et ON et.id = r.entity_type_id "
        "WHERE et.kind='card' AND r.owner_hash=? AND r.is_deleted=0",
        (owner_hash,),
    ).fetchall()
    cards: dict[str, dict] = {}
    for type_key, data_str in rows:
        cards[type_key] = json.loads(data_str)
    return cards


def _find_key_in_dict(data: dict, segment: str) -> str | None:
    """在一层 dict 中宽松匹配键，返回真实键。"""
    key = _match_key(segment)
    for real_key in data.keys():
        if _match_key(real_key) == key:
            return real_key
    return None


def _resolve_ref_value(card_data: dict, path: list[str], ref_raw: str):
    """按引用路径在角色卡 data 中取值；单段全树扫描，多段逐级匹配。"""
    if len(path) == 1:
        target_key = _match_key(path[0])
        found: list = []

        def scan(node):
            if isinstance(node, dict):
                for k, v in node.items():
                    if not isinstance(v, dict) and _match_key(k) == target_key:
                        found.append(v)
                    if isinstance(v, dict):
                        scan(v)

        scan(card_data)
        if not found:
            raise StateTableError(f"关联引用“{ref_raw}”在角色卡中找不到字段")
        if len(found) > 1:
            raise StateTableError(
                f"关联引用“{ref_raw}”匹配到多个同名字段，请在模板中写完整路径"
            )
        return found[0]

    cursor = card_data
    for depth, seg in enumerate(path):
        real_key = _find_key_in_dict(cursor, seg) if isinstance(cursor, dict) else None
        if real_key is None:
            raise StateTableError(
                f"关联引用“{ref_raw}”第 {depth + 1} 段“{seg}”在角色卡中不存在"
            )
        cursor = cursor[real_key]
    if isinstance(cursor, dict):
        raise StateTableError(f"关联引用“{ref_raw}”定位到的是目录而非字段")
    return cursor


def _eval_ast(node, cards: dict[str, dict]):
    """对关联表达式 AST 代入角色卡真实值求值。"""
    if isinstance(node, ConstNode):
        return node.value

    if isinstance(node, RefNode):
        card_data = cards.get(node.template)
        if card_data is None:
            raise StateTableError(
                f"缺少角色卡模板“{node.template}”对应的角色卡，请先创建该角色卡"
            )
        return _resolve_ref_value(card_data, node.path, node.raw)

    if isinstance(node, BinOpNode):
        left = _eval_ast(node.left, cards)
        right = _eval_ast(node.right, cards)
        try:
            if node.op == "+":
                result = left + right
            elif node.op == "-":
                result = left - right
            elif node.op == "*":
                result = left * right
            else:  # "/"
                # 与编译期规则一致：全 int 走整除，含 float 走普通除法
                if isinstance(left, float) or isinstance(right, float):
                    result = left / right
                else:
                    if right == 0:
                        raise StateTableError("关联表达式除数为 0")
                    result = left // right
        except TypeError as e:
            raise StateTableError("关联表达式包含不可计算的文本值") from e
        if isinstance(result, float):
            result = round(result, 2)
        return result

    raise StateTableError("关联表达式存在未知节点，无法求值")


def _build_initial_data(nodes: dict, cards: dict[str, dict]) -> dict:
    """按模板树初始化状态表 data：普通字段为 None，关联字段快照求值。"""

    def build(parent_id) -> dict:
        group: dict = {}
        children = [
            nid for nid, n in nodes.items() if n["parent_id"] == parent_id
        ]
        children.sort(key=lambda nid: nodes[nid]["sort_order"])
        for nid in children:
            node = nodes[nid]
            label = node["label"]
            if node["field_type"] == "group":
                group[label] = build(nid)
                continue

            if node["bind_type"] == "none" or not node["bind_ast"]:
                group[label] = None
            else:
                ast = load_ast(node["bind_ast"])
                group[label] = _eval_ast(ast, cards)
        return group

    return build(None)


# ---------------------------------------------------------------------------
# 建表 / 列表 / 详情
# ---------------------------------------------------------------------------

def _create_one(
    conn, owner_hash: str, template_name: str
) -> str:
    entity_type_id, nodes = _load_status_template(conn, template_name)

    exists = conn.execute(
        "SELECT 1 FROM records r "
        "JOIN entity_types et ON et.id = r.entity_type_id "
        "WHERE r.owner_hash=? AND r.name=? AND r.is_deleted=0 "
        "AND et.kind='status'",
        (owner_hash, template_name),
    ).fetchone()
    if exists:
        raise StateTableError(f"你已拥有状态表“{template_name}”，不能重复创建")

    cards = _load_owner_cards(conn, owner_hash)
    data = _build_initial_data(nodes, cards)

    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO records (entity_type_id, name, owner_hash, data, "
        "version, is_deleted, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, 1, 0, ?, ?)",
        (
            entity_type_id,
            template_name,
            owner_hash,
            json.dumps(data, ensure_ascii=False),
            now,
            now,
        ),
    )
    return template_name


def _create_tables_core(
    group_id: int, owner_hash: str, names: list[str]
) -> dict:
    created: list[str] = []
    failed: list[tuple[str, str]] = []
    for name in names:
        # 每张表独立事务：单表失败（如缺角色卡）不影响其他表
        with group_connection(group_id) as conn:
            try:
                _create_one(conn, owner_hash, name)
                created.append(name)
            except StateTableError as e:
                failed.append((name, str(e)))
    return {"created": created, "failed": failed}


def _list_tables_core(group_id: int, owner_hash: str | None) -> list[dict]:
    owner_clause = "" if owner_hash is None else "AND r.owner_hash=?"
    sql = (
        "SELECT r.id, r.name, r.owner_hash, r.entity_type_id "
        "FROM records r JOIN entity_types et ON et.id = r.entity_type_id "
        "WHERE r.is_deleted=0 AND et.kind='status' "
        f"{owner_clause} ORDER BY r.id"
    )
    params = () if owner_hash is None else (owner_hash,)
    with group_connection(group_id) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [
        {"id": r[0], "name": r[1], "owner_hash": r[2], "entity_type_id": r[3]}
        for r in rows
    ]


def _get_record(conn, name: str, owner_hash: str | None) -> dict:
    base_sql = (
        "SELECT r.id, r.entity_type_id, r.owner_hash, r.data, r.version "
        "FROM records r JOIN entity_types et ON et.id = r.entity_type_id "
        "WHERE r.name=? AND r.is_deleted=0 AND et.kind='status'"
    )
    if owner_hash is None:
        row = conn.execute(base_sql, (name,)).fetchone()
    else:
        row = conn.execute(
            base_sql + " AND r.owner_hash=?", (name, owner_hash)
        ).fetchone()
    if not row:
        scope = f"“{owner_hash}”名下" if owner_hash else ""
        raise StateTableError(f"状态表{scope}“{name}”不存在")
    return {
        "id": row[0],
        "entity_type_id": row[1],
        "owner_hash": row[2],
        "data": json.loads(row[3]),
        "version": row[4],
    }


def _get_detail_core(
    group_id: int, name: str, owner_hash: str | None
) -> tuple[str, list[str]]:
    with group_connection(group_id) as conn:
        record = _get_record(conn, name, owner_hash)
        rows = conn.execute(
            "SELECT label FROM entity_types WHERE id=?",
            (record["entity_type_id"],),
        ).fetchone()
        title = rows[0] if rows else name
        lines = render_state_data(record["data"])
    return title, lines


# ---------------------------------------------------------------------------
# 渲染
# ---------------------------------------------------------------------------

def _is_block_list(value) -> bool:
    return (
        isinstance(value, list)
        and value
        and all(isinstance(x, dict) and "name" in x for x in value)
    )


def render_state_data(data: dict, level: int = 1, lines: list | None = None) -> list[str]:
    """把状态表 data 渲染为可读行；dict 为目录，list 为多值/命名块。"""
    if lines is None:
        lines = []

    for key, value in data.items():
        if isinstance(value, dict):
            lines.append("#" * level + key)
            render_state_data(value, level + 1, lines)
        elif value is None:
            lines.append(key)
        elif _is_block_list(value):
            lines.append(key)
            for block in value:
                lines.append(f"[{block['name']}]")
                if block.get("desc"):
                    lines.append(block["desc"])
                lines.append("")  # 块后空行，保证 [] 块前后换行
            if lines and lines[-1] == "":
                lines.pop()  # 末尾不留多余空行
        elif isinstance(value, list):
            lines.append(f"{key}{'、'.join(format_value(v) for v in value)}")
        else:
            lines.append(f"{key}{format_value(value)}")
    return lines


# ---------------------------------------------------------------------------
# 字段定位与写入
# ---------------------------------------------------------------------------

def _nav_path(data: dict, label_path: list[str]):
    """按模板真实 label 路径进入父 dict，返回 (parent, leaf_key)。"""
    cursor = data
    for key in label_path[:-1]:
        if not isinstance(cursor, dict) or key not in cursor:
            raise StateTableError(f"状态表数据结构异常，缺少目录“{key}”")
        cursor = cursor[key]
        if not isinstance(cursor, dict):
            raise StateTableError(f"路径“{key}”不是目录")
    leaf = label_path[-1]
    if not isinstance(cursor, dict):
        raise StateTableError("状态表数据结构异常，无法定位字段")
    return cursor, leaf


def _resolve_custom_path(data: dict, user_path: str, create: bool):
    """模板未命中时，在实例 data 中定位/新建模板外字段。

    返回 (parent, leaf_real_key, exists)；中间目录必须已存在，不自动建目录。
    """
    segments = [s.strip() for s in user_path.split(">") if s.strip()]
    if not segments:
        raise StateTableError("字段路径为空")

    cursor = data
    for i, seg in enumerate(segments):
        if not isinstance(cursor, dict):
            raise StateTableError(f"路径第 {i} 段“{seg}”不是目录")
        real_key = _find_key_in_dict(cursor, seg)
        last = i == len(segments) - 1

        if not last:
            if real_key is None or not isinstance(cursor[real_key], dict):
                raise StateTableError(f"路径第 {i + 1} 段“{seg}”无法匹配已有目录")
            cursor = cursor[real_key]
            continue

        if real_key is not None:
            if isinstance(cursor[real_key], dict):
                raise StateTableError(f"“{seg}”是目录而非字段，请继续向下定位")
            return cursor, real_key, True

        if not create:
            raise StateTableError(f"字段“{seg}”不存在")

        new_key = normalize_field_label(seg)
        return cursor, new_key, False

    raise StateTableError("字段路径解析失败")  # 理论不可达


def _locate_writable(conn, record: dict, user_path: str, create: bool):
    """定位可写字段，返回 (parent, leaf, meta)。

    meta 含 value_type / bind_type / custom；模板字段优先，未命中再走实例自定义。
    """
    _, nodes = _load_status_template_by_id(conn, record["entity_type_id"])

    try:
        located = locate_field(nodes, user_path)
    except FieldPathError:
        parent, leaf, exists = _resolve_custom_path(
            record["data"], user_path, create
        )
        return parent, leaf, {
            "value_type": "str",
            "bind_type": "none",
            "custom": True,
            "exists": exists,
        }

    node = nodes[located.node_id]
    parent, leaf = _nav_path(record["data"], located.label_path)
    return parent, leaf, {
        "value_type": node["value_type"],
        "bind_type": node["bind_type"],
        "custom": False,
        "exists": leaf in parent,
    }


def _load_status_template_by_id(conn, entity_type_id: int) -> tuple[int, dict]:
    rows = conn.execute(
        "SELECT id, parent_id, label, field_type, value_type, "
        "bind_type, bind_ast, sort_order "
        "FROM field_defs WHERE entity_type_id=? ORDER BY sort_order",
        (entity_type_id,),
    ).fetchall()
    nodes = {
        r[0]: {
            "parent_id": r[1],
            "label": r[2],
            "field_type": r[3],
            "value_type": r[4],
            "bind_type": r[5],
            "bind_ast": r[6],
            "sort_order": r[7],
        }
        for r in rows
    }
    return entity_type_id, nodes


def _save(conn, record_id: int, data: dict, version: int) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    conn.execute(
        "UPDATE records SET data=?, version=?, updated_at=? WHERE id=?",
        (json.dumps(data, ensure_ascii=False), version + 1, now, record_id),
    )


def _update_core(
    group_id: int, owner_hash: str, table_name: str,
    field_path: str, raw_value: str,
) -> dict:
    with group_connection(group_id) as conn:
        record = _get_record(conn, table_name, owner_hash)
        parent, leaf, meta = _locate_writable(
            conn, record, field_path, create=False
        )

        if meta["bind_type"] != "none":
            raise StateTableError("关联字段由角色卡快照生成，不能手动修改")

        try:
            value = coerce_value(raw_value, meta["value_type"])
        except ValueTypeError as e:
            raise StateTableError(str(e)) from e

        parent[leaf] = value
        _save(conn, record["id"], record["data"], record["version"])
        return {"table": table_name, "field": leaf, "value": format_value(value)}


def _append_core(
    group_id: int, owner_hash: str, table_name: str,
    field_path: str, text: str,
) -> dict:
    items = parse_append_text(text)

    with group_connection(group_id) as conn:
        record = _get_record(conn, table_name, owner_hash)
        parent, leaf, meta = _locate_writable(
            conn, record, field_path, create=True
        )

        if meta["bind_type"] != "none":
            raise StateTableError("关联字段为只读快照，不能追加值")
        if not meta["custom"] and meta["value_type"] in ("int", "float"):
            raise StateTableError(
                "数值字段不支持追加多个值，请用「修改状态」整体覆盖"
            )

        current = parent.get(leaf)
        if current is None or current == "":
            merged: list = []
        elif isinstance(current, list):
            merged = list(current)
        else:
            merged = [str(current)]

        for item in items:
            if item.kind == "block":
                if merged and not _is_block_list(merged):
                    raise StateTableError(
                        f"字段“{leaf.rstrip('：')}”当前是普通多值，"
                        "不能混入 [值名] 描述块"
                    )
                merged.append({"name": item.name, "desc": item.desc})
            else:
                if _is_block_list(merged):
                    raise StateTableError(
                        f"字段“{leaf.rstrip('：')}”当前是命名描述块，"
                        "请用 [值名] 形式追加"
                    )
                merged.extend(item.values)

        parent[leaf] = merged
        _save(conn, record["id"], record["data"], record["version"])
        return {"table": table_name, "field": leaf, "count": len(merged)}


def _delete_values_core(
    group_id: int, owner_hash: str, table_name: str,
    field_path: str, values_text: str,
) -> dict:
    names = parse_delete_names(values_text)

    with group_connection(group_id) as conn:
        record = _get_record(conn, table_name, owner_hash)

        # 未给字段路径：删除整张表（交由插件二次确认后调用 delete_table）
        if not field_path.strip():
            raise StateTableError("缺少要删除的字段路径")

        parent, leaf, meta = _locate_writable(
            conn, record, field_path, create=False
        )
        if meta["bind_type"] != "none":
            raise StateTableError("关联字段为只读快照，不能删除其值")

        current = parent.get(leaf)

        # 有字段、无值名：清空整个字段（模板字段保留键位置为 None，自定义字段移除）
        if not names:
            if meta["custom"]:
                parent.pop(leaf, None)
            else:
                parent[leaf] = None
            _save(conn, record["id"], record["data"], record["version"])
            return {"table": table_name, "field": leaf, "mode": "field"}

        if current is None:
            raise StateTableError(f"字段“{leaf.rstrip('：')}”当前没有可删除的值")

        for name in names:
            key = _match_key(name)
            if _is_block_list(current):
                idx = next(
                    (i for i, b in enumerate(current)
                     if _match_key(b["name"]) == key),
                    None,
                )
                if idx is None:
                    raise StateTableError(f"未找到名为“{name}”的值块")
                current.pop(idx)
            elif isinstance(current, list):
                idx = next(
                    (i for i, v in enumerate(current)
                     if _match_key(str(v)) == key),
                    None,
                )
                if idx is None:
                    raise StateTableError(f"未找到值“{name}”")
                current.pop(idx)
            else:
                if _match_key(str(current)) == key:
                    current = None
                else:
                    raise StateTableError(f"值“{name}”与字段当前值不匹配")

        parent[leaf] = current
        _save(conn, record["id"], record["data"], record["version"])
        return {"table": table_name, "field": leaf, "mode": "values",
                "count": len(names)}


def _delete_table_core(group_id: int, owner_hash: str, table_name: str) -> None:
    with group_connection(group_id) as conn:
        record = _get_record(conn, table_name, owner_hash)
        conn.execute("DELETE FROM records WHERE id=?", (record["id"],))


# ---------------------------------------------------------------------------
# 异步对外接口
# ---------------------------------------------------------------------------

async def create_state_tables(
    group_id: int, owner_hash: str, names: list[str]
) -> dict:
    return await asyncio.to_thread(
        _create_tables_core, group_id, owner_hash, names
    )


async def list_state_tables(
    group_id: int, owner_hash: str | None = None
) -> list[dict]:
    return await asyncio.to_thread(_list_tables_core, group_id, owner_hash)


async def get_state_detail(
    group_id: int, table_name: str, owner_hash: str | None = None
) -> tuple[str, list[str]]:
    return await asyncio.to_thread(
        _get_detail_core, group_id, table_name, owner_hash
    )


async def update_state_field(
    group_id: int, owner_hash: str, table_name: str,
    field_path: str, raw_value: str,
) -> dict:
    return await asyncio.to_thread(
        _update_core, group_id, owner_hash, table_name, field_path, raw_value
    )


async def append_state_field(
    group_id: int, owner_hash: str, table_name: str,
    field_path: str, text: str,
) -> dict:
    return await asyncio.to_thread(
        _append_core, group_id, owner_hash, table_name, field_path, text
    )


async def delete_state_values(
    group_id: int, owner_hash: str, table_name: str,
    field_path: str, values_text: str,
) -> dict:
    return await asyncio.to_thread(
        _delete_values_core, group_id, owner_hash,
        table_name, field_path, values_text,
    )


async def delete_state_table(
    group_id: int, owner_hash: str, table_name: str
) -> None:
    await asyncio.to_thread(
        _delete_table_core, group_id, owner_hash, table_name
    )
