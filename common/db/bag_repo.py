"""玩家背包数据层 + 物品使用（<影响> 首次真正执行）。

背包独立成表 ``bags``，每用户一行版本化 JSON（见 schema.BAGS_TABLE），
不与角色卡/状态表的 records 混用：

``{"version": 1, "items": {物品名: 数量}}``

- 允许加入未在物品模板中定义的名字（只有名字与数量）；
- 同名物品堆叠，查看时由插件渲染为 ``名字*n``；
- 添加/丢弃/使用均在单个事务内完成，数量不足或影响执行出错整批回滚。

使用物品：

- 读取物品的全部 ``bind_type='effect'`` 字段，按使用数量逐次求值并写回
  使用者本人的角色卡/状态表数值字段（复用 state_repo 的 AST 求值与宽松寻址）；
- 物品带 ``no_consume`` 标记（模板内独立行 ``<不消耗>``）时不扣数量，
  拥有至少 1 个即可按次数触发；否则校验并扣除使用数量；
- 未定义物品没有影响、也没有不消耗标记，使用时无效果并默认消耗。

本层只操作数据库与数值，不依赖 NoneBot。
"""

import asyncio
import json
from datetime import datetime

from plugins.robot_middleware.calc_parser import (
    BinOpNode,
    RefNode,
    load_ast,
)
from plugins.robot_middleware.path_locator import (
    FieldPathError,
    _match_key,
    locate_field,
)
from plugins.robot_middleware.value_coerce import format_value
from .manager import group_connection
from .state_repo import StateTableError, _eval_ast, _find_key_in_dict

BAG_DATA_VERSION = 1
FLAG_NO_CONSUME = "no_consume"


class BagError(Exception):
    """背包业务异常，消息可直接回复用户。"""


# ---------------------------------------------------------------------------
# 背包 JSON 读写
# ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _empty_data() -> dict:
    return {"version": BAG_DATA_VERSION, "items": {}}


def _load_bag(conn, owner_hash: str):
    row = conn.execute(
        "SELECT id, data FROM bags WHERE owner_hash=?", (owner_hash,)
    ).fetchone()
    if row is None:
        return None, None
    return row[0], json.loads(row[1])


def _get_or_create_bag(conn, owner_hash: str):
    bag_id, data = _load_bag(conn, owner_hash)
    if bag_id is not None:
        data.setdefault("items", {})
        return bag_id, data

    data = _empty_data()
    cursor = conn.execute(
        "INSERT INTO bags (owner_hash, data, version, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (owner_hash, json.dumps(data, ensure_ascii=False),
         BAG_DATA_VERSION, _now(), _now()),
    )
    return cursor.lastrowid, data


def _save_bag(conn, bag_id: int, data: dict) -> None:
    conn.execute(
        "UPDATE bags SET data=?, version=version+1, updated_at=? WHERE id=?",
        (json.dumps(data, ensure_ascii=False), _now(), bag_id),
    )


def _aggregate(entries: list[tuple[str, int]]) -> dict[str, int]:
    """同名数量合并，保持首次出现顺序。"""
    merged: dict[str, int] = {}
    for name, qty in entries:
        merged[name] = merged.get(name, 0) + qty
    return merged


# ---------------------------------------------------------------------------
# 初始化 / 查询 / 添加 / 丢弃
# ---------------------------------------------------------------------------

def _init_bag_core(group_id: int, owner_hash: str) -> bool:
    with group_connection(group_id) as conn:
        bag_id, _ = _load_bag(conn, owner_hash)
        if bag_id is not None:
            return False
        _get_or_create_bag(conn, owner_hash)
        return True


def _get_items_core(group_id: int, owner_hash: str) -> dict[str, int]:
    with group_connection(group_id) as conn:
        _, data = _load_bag(conn, owner_hash)
    if not data:
        return {}
    return dict(data.get("items", {}))


def _add_core(group_id: int, owner_hash: str, entries) -> dict[str, int]:
    merged = _aggregate(entries)
    with group_connection(group_id) as conn:
        bag_id, data = _get_or_create_bag(conn, owner_hash)
        items = data["items"]
        for name, qty in merged.items():
            items[name] = items.get(name, 0) + qty
        _save_bag(conn, bag_id, data)
        return dict(items)


def _drop_core(group_id: int, owner_hash: str, entries) -> dict[str, int]:
    merged = _aggregate(entries)
    with group_connection(group_id) as conn:
        bag_id, data = _get_or_create_bag(conn, owner_hash)
        items = data["items"]

        # 先整批校验，再扣减：任一物品不足则全部不动（异常回滚）
        for name, qty in merged.items():
            owned = items.get(name, 0)
            if owned < qty:
                raise BagError(
                    f"“{name}”数量不足：需要丢弃 {qty} 个，当前只有 {owned} 个"
                )

        for name, qty in merged.items():
            left = items[name] - qty
            if left <= 0:
                items.pop(name, None)
            else:
                items[name] = left

        _save_bag(conn, bag_id, data)
        return dict(items)


# ---------------------------------------------------------------------------
# 使用物品：影响执行
# ---------------------------------------------------------------------------

def _load_instances(conn, owner_hash: str) -> dict[str, dict]:
    """加载本人角色卡 + 状态表实例，按模板 type_key 索引（与 state_repo 同构）。"""
    rows = conn.execute(
        "SELECT r.id, et.type_key, et.kind, r.data FROM records r "
        "JOIN entity_types et ON et.id = r.entity_type_id "
        "WHERE r.owner_hash=? AND r.is_deleted=0 AND et.kind IN ('card','status')",
        (owner_hash,),
    ).fetchall()

    instances: dict[str, dict] = {}
    for record_id, type_key, kind, data_str in rows:
        # 同一角色卡模板存在多张卡时沿用 state_repo 的覆盖语义（一模板一卡）
        instances[type_key] = {
            "record_id": record_id,
            "kind": kind,
            "data": json.loads(data_str),
        }
    return instances


def _load_item_plan(conn, item_name: str):
    """返回 (entity_type_id, flags, effect_fields)；未定义物品返回 (None, [], [])。"""
    row = conn.execute(
        "SELECT id, flags FROM entity_types WHERE type_key=? AND kind='item'",
        (item_name,),
    ).fetchone()
    if row is None:
        return None, [], []

    entity_type_id, flags_raw = row
    flags = json.loads(flags_raw) if flags_raw else []

    effect_rows = conn.execute(
        "SELECT label, bind_ast FROM field_defs "
        "WHERE entity_type_id=? AND bind_type='effect' ORDER BY sort_order, id",
        (entity_type_id,),
    ).fetchall()
    effects = [(label, load_ast(ast_json)) for label, ast_json in effect_rows]
    return entity_type_id, flags, effects


def _target_field_meta(conn, ref: RefNode) -> tuple[str, str]:
    """校验影响目标是可写的 int/float 普通字段，返回 (value_type, 显示名)。"""
    tpl_row = conn.execute(
        "SELECT id FROM entity_types WHERE type_key=? AND kind IN ('card','status')",
        (ref.template,),
    ).fetchone()
    if tpl_row is None:
        raise BagError(f"影响目标模板“{ref.template}”不存在")
    entity_type_id = tpl_row[0]

    rows = conn.execute(
        "SELECT id, parent_id, label, field_type, value_type, bind_type "
        "FROM field_defs WHERE entity_type_id=?",
        (entity_type_id,),
    ).fetchall()
    nodes = {
        r[0]: {
            "parent_id": r[1],
            "label": r[2],
            "field_type": r[3],
            "value_type": r[4],
            "bind_type": r[5],
        }
        for r in rows
    }

    try:
        located = locate_field(nodes, ">".join(ref.path))
    except FieldPathError as e:
        raise BagError(str(e)) from e

    node = nodes[located.node_id]
    if node["field_type"] == "group":
        raise BagError(f"影响目标“{ref.raw}”是目录而非数值字段")
    if node["value_type"] not in ("int", "float"):
        raise BagError(f"影响目标“{ref.raw}”必须是 int/float 数值字段")
    if node["bind_type"] in ("direct", "computed"):
        raise BagError(f"影响目标“{ref.raw}”是关联字段（只读快照），不能被物品修改")

    display = located.label_path[-1].rstrip("：")
    return node["value_type"], display


def _locate_leaf(data: dict, path: list[str], ref_raw: str):
    """在实例 JSON 上定位叶子，返回 (父dict, 真实键, 当前值)；规则同 state_repo。"""
    if len(path) == 1:
        target_key = _match_key(path[0])
        hits: list[tuple[dict, str]] = []

        def scan(obj) -> None:
            if not isinstance(obj, dict):
                return
            for key, value in obj.items():
                if not isinstance(value, dict) and _match_key(key) == target_key:
                    hits.append((obj, key))
                if isinstance(value, dict):
                    scan(value)

        scan(data)
        if not hits:
            raise BagError(f"影响引用“{ref_raw}”在玩家数据中找不到字段")
        if len(hits) > 1:
            raise BagError(f"影响引用“{ref_raw}”匹配到多个同名字段，请写完整路径")
        parent, real_key = hits[0]
        return parent, real_key, parent[real_key]

    cursor = data
    for depth, segment in enumerate(path[:-1]):
        real_key = _find_key_in_dict(cursor, segment) if isinstance(cursor, dict) else None
        if real_key is None:
            raise BagError(
                f"影响引用“{ref_raw}”第 {depth + 1} 段“{segment}”在玩家数据中不存在"
            )
        cursor = cursor[real_key]
        if not isinstance(cursor, dict):
            raise BagError(f"影响引用“{ref_raw}”路径中途定位到字段而非目录")

    real_key = _find_key_in_dict(cursor, path[-1]) if isinstance(cursor, dict) else None
    if real_key is None:
        raise BagError(f"影响引用“{ref_raw}”在玩家数据中找不到字段")
    return cursor, real_key, cursor[real_key]


def _coerce_number(value, target_type: str):
    if isinstance(value, bool):
        raise BagError("影响运算得到了非数值结果")
    if target_type == "float":
        return round(float(value), 2)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        raise BagError("目标为 int 字段，但运算结果出现小数；请改用 float 字段或调整表达式")
    raise BagError("影响运算得到非数值结果（文本不能参与算术）")


def _effect_target(ast) -> RefNode:
    """从影响 AST 取出被写回的左值引用。"""
    if isinstance(ast, BinOpNode) and isinstance(ast.left, RefNode):
        return ast.left
    if isinstance(ast, RefNode):
        return ast
    raise BagError(
        "影响表达式必须形如“模板>>字段 + 数值”，且被修改字段位于运算符左侧"
    )


def _transfer_core(
    group_id: int, from_owner: str, to_owner: str, entries
) -> dict:
    """同一事务内把物品从 from 背包转移到 to 背包；不足整批回滚。"""
    if from_owner == to_owner:
        raise BagError("不能把物品给予自己")

    merged = _aggregate(entries)
    with group_connection(group_id) as conn:
        from_id, from_data = _load_bag(conn, from_owner)
        if from_id is None:
            raise BagError("你的背包是空的，没有可给予的物品")
        from_items = from_data["items"]

        for name, qty in merged.items():
            owned = from_items.get(name, 0)
            if owned < qty:
                raise BagError(
                    f"“{name}”数量不足：需要给予 {qty} 个，当前只有 {owned} 个"
                )

        for name, qty in merged.items():
            left = from_items[name] - qty
            if left <= 0:
                from_items.pop(name, None)
            else:
                from_items[name] = left
        _save_bag(conn, from_id, from_data)

        to_id, to_data = _get_or_create_bag(conn, to_owner)
        to_items = to_data["items"]
        for name, qty in merged.items():
            to_items[name] = to_items.get(name, 0) + qty
        _save_bag(conn, to_id, to_data)

        return {
            "given": list(merged.items()),
            "from_items": dict(from_items),
            "to_items": dict(to_items),
        }


def _set_qty_core(group_id: int, owner_hash: str, name: str, qty: int) -> dict:
    """直接覆盖某物品数量（GM 设置）；qty<=0 时移除该物品。"""
    name = (name or "").strip()
    if not name:
        raise BagError("物品名不能为空")

    with group_connection(group_id) as conn:
        bag_id, data = _get_or_create_bag(conn, owner_hash)
        items = data["items"]
        if qty <= 0:
            items.pop(name, None)
            final = 0
        else:
            items[name] = qty
            final = qty
        _save_bag(conn, bag_id, data)
        return {"name": name, "qty": final, "items": dict(items)}


def _clear_core(group_id: int, owner_hash: str) -> dict:
    """清空背包内全部物品，保留背包行（版本号递增）。"""
    with group_connection(group_id) as conn:
        bag_id, data = _load_bag(conn, owner_hash)
        if bag_id is None:
            return {"kinds": 0, "total": 0, "items": {}}
        old = data.get("items", {})
        summary = {"kinds": len(old), "total": sum(old.values())}
        data["items"] = {}
        _save_bag(conn, bag_id, data)
        summary["items"] = {}
        return summary


def _use_core(
    group_id: int,
    bag_owner: str,
    entries,
    effect_owner: str | None = None,
) -> dict:
    """使用物品。

    - ``bag_owner``：物品从谁的背包扣除（消耗/不消耗判定）；
    - ``effect_owner``：``<影响>`` 作用于谁的角色卡/状态表，默认与背包同一人；
      “对他人使用”时由调用方传入目标 owner，实现扣自己的物品、改对方的数据。
    """
    effect_owner = effect_owner or bag_owner
    merged = _aggregate(entries)

    with group_connection(group_id) as conn:
        bag_id, bag_data = _get_or_create_bag(conn, bag_owner)
        items = bag_data["items"]
        instances = _load_instances(conn, effect_owner)
        # AST 求值上下文：模板名 -> 实例 data（同一可变对象，写回后后续求值可见）
        eval_context = {name: inst["data"] for name, inst in instances.items()}

        # 变化聚合：key=(模板, 路径元组) -> [显示名, 初始值, 最新值]
        changes: dict[tuple, list] = {}
        dirty: set[str] = set()

        used_lines: list[str] = []
        consumed: dict[str, int] = {}
        no_consume_used: list[str] = []
        undefined_used: list[str] = []
        target_word = "目标玩家" if effect_owner != bag_owner else "你"

        for item_name, qty in merged.items():
            owned = items.get(item_name, 0)
            _, flags, effects = _load_item_plan(conn, item_name)
            no_consume = FLAG_NO_CONSUME in flags

            # 库存校验：消耗品必须够 qty；不消耗品拥有至少 1 个即可
            if no_consume:
                if owned < 1:
                    raise BagError(f"你没有拥有“{item_name}”，无法使用")
            else:
                if owned < qty:
                    raise BagError(
                        f"“{item_name}”数量不足：需要使用 {qty} 个，当前只有 {owned} 个"
                    )

            if not effects:
                undefined_used.append(item_name)

            # 按使用次数逐次执行该物品的全部影响字段（基于最新值累积）
            for _ in range(qty):
                for _label, ast in effects:
                    target_ref = _effect_target(ast)
                    target_type, display = _target_field_meta(conn, target_ref)

                    inst = instances.get(target_ref.template)
                    if inst is None:
                        raise BagError(
                            f"{target_word}缺少“{target_ref.template}”对应的角色卡"
                            "或状态表，请先创建后再使用该物品"
                        )

                    parent, real_key, old_value = _locate_leaf(
                        inst["data"], target_ref.path, target_ref.raw
                    )
                    if old_value is None:
                        raise BagError(
                            f"{target_word}的目标字段“{display}”当前没有数值，"
                            "请先填写后再使用物品"
                        )

                    try:
                        new_value = _eval_ast(ast, eval_context)
                    except StateTableError as e:
                        raise BagError(str(e)) from e
                    new_value = _coerce_number(new_value, target_type)

                    change_key = (target_ref.template, tuple(target_ref.path))
                    if change_key not in changes:
                        changes[change_key] = [display, old_value, new_value]
                    else:
                        changes[change_key][2] = new_value

                    parent[real_key] = new_value
                    dirty.add(target_ref.template)

            # 扣减：不消耗品保留库存；其余扣除 qty
            if no_consume:
                no_consume_used.append(item_name)
            else:
                left = owned - qty
                if left <= 0:
                    items.pop(item_name, None)
                else:
                    items[item_name] = left
                consumed[item_name] = qty

            used_lines.append(f"{item_name}*{qty}")

        # 持久化被改动的角色卡/状态表
        now = _now()
        for template_name in dirty:
            inst = instances[template_name]
            conn.execute(
                "UPDATE records SET data=?, version=version+1, updated_at=? WHERE id=?",
                (json.dumps(inst["data"], ensure_ascii=False),
                 now, inst["record_id"]),
            )

        _save_bag(conn, bag_id, bag_data)

        effect_lines = []
        for display, initial, final in changes.values():
            delta = final - initial
            sign = "+" if delta >= 0 else ""
            effect_lines.append(
                f"{display} {format_value(initial)}→{format_value(final)}"
                f"（{sign}{format_value(delta)}）"
            )

        return {
            "used": used_lines,
            "consumed": consumed,
            "no_consume": no_consume_used,
            "no_effect": undefined_used,
            "effects": effect_lines,
            "items": dict(items),
        }


# ---------------------------------------------------------------------------
# 异步接口
# ---------------------------------------------------------------------------

async def init_bag(group_id: int, owner_hash: str) -> bool:
    return await asyncio.to_thread(_init_bag_core, group_id, owner_hash)


async def get_items(group_id: int, owner_hash: str) -> dict[str, int]:
    return await asyncio.to_thread(_get_items_core, group_id, owner_hash)


async def add_entries(group_id: int, owner_hash: str, entries) -> dict[str, int]:
    return await asyncio.to_thread(_add_core, group_id, owner_hash, entries)


async def drop_entries(group_id: int, owner_hash: str, entries) -> dict[str, int]:
    return await asyncio.to_thread(_drop_core, group_id, owner_hash, entries)


async def use_entries(group_id: int, owner_hash: str, entries) -> dict:
    return await asyncio.to_thread(_use_core, group_id, owner_hash, entries)


async def use_on_target(
    group_id: int,
    from_owner: str,
    target_owner: str,
    entries,
) -> dict:
    """从 from_owner 背包扣物品，把 <影响> 作用到 target_owner 的卡/状态表。"""
    return await asyncio.to_thread(
        _use_core, group_id, from_owner, entries, target_owner
    )


async def transfer_entries(
    group_id: int,
    from_owner: str,
    to_owner: str,
    entries,
) -> dict:
    """玩家间转移物品，单事务扣己加彼。"""
    return await asyncio.to_thread(
        _transfer_core, group_id, from_owner, to_owner, entries
    )


async def set_qty(
    group_id: int, owner_hash: str, name: str, qty: int
) -> dict:
    """管理员直接把某物品数量覆盖为 qty（0 清除）。"""
    return await asyncio.to_thread(
        _set_qty_core, group_id, owner_hash, name, qty
    )


async def clear_bag(group_id: int, owner_hash: str) -> dict:
    """清空指定背包的全部物品。"""
    return await asyncio.to_thread(_clear_core, group_id, owner_hash)
