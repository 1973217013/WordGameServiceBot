"""状态表模板数据层：加载角色卡模板引用环境，预编译通过后写入状态表模板。

与 ``template_repo`` 共用 entity_types / field_defs 表，以 ``kind='status'``
区分；关联字段的 bind_type / bind_expr / bind_ast 随字段一并写入。
本模块只负责状态表模板的结构入库，玩家状态实例（快照求值）在后续阶段实现。
"""

import asyncio
from datetime import datetime

from plugins.robot_middleware.path_locator import (
    FieldPathError,
    locate_field,
)
from plugins.robot_middleware.status_compiler import (
    CardTemplateIndex,
    StatusCompileError,
    _compile_field,
    compile_status_template,
    parse_status_declaration,
)
from .manager import group_connection


class StatusError(Exception):
    """状态相关业务异常，消息可直接回复用户。"""


def _load_card_templates(conn) -> dict:
    """读取全部 kind='card' 的角色卡模板字段，组装成编译器所需的引用环境。"""
    rows = conn.execute(
        "SELECT et.type_key, fd.id, fd.parent_id, fd.label, fd.field_type, "
        "fd.value_type "
        "FROM entity_types et "
        "JOIN field_defs fd ON fd.entity_type_id = et.id "
        "WHERE et.kind = 'card'"
    ).fetchall()

    card_templates: dict = {}
    for type_key, node_id, parent_id, label, field_type, value_type in rows:
        tpl = card_templates.setdefault(type_key, {"nodes": {}, "roots": []})
        tpl["nodes"][node_id] = {
            "parent_id": parent_id,
            "label": label,
            "field_type": field_type,
            "value_type": value_type,
        }

    for tpl in card_templates.values():
        tpl["roots"] = [
            nid for nid, node in tpl["nodes"].items() if node["parent_id"] is None
        ]
    return card_templates


def _insert_status_tree(conn, entity_type_id: int, compiled_root) -> int:
    def insert_group(node, parent_id, order: int) -> int:
        if node.title:
            cursor = conn.execute(
                "INSERT INTO field_defs (entity_type_id, parent_id, label, field_type, "
                "sort_order) VALUES (?, ?, ?, 'group', ?)",
                (entity_type_id, parent_id, node.title, order),
            )
            group_id = cursor.lastrowid
            order += 1
        else:
            # 虚拟根（title 为空）不建 group：其字段直接挂 parent_id，根级即 None
            group_id = parent_id

        for cf in node.fields:
            conn.execute(
                "INSERT INTO field_defs (entity_type_id, parent_id, label, field_type, "
                "value_type, bind_type, bind_expr, bind_ast, sort_order) "
                "VALUES (?, ?, ?, 'text', ?, ?, ?, ?, ?)",
                (
                    entity_type_id,
                    group_id,
                    cf.label,
                    cf.value_type,
                    cf.bind_type,
                    cf.bind_expr,
                    cf.bind_ast,
                    order,
                ),
            )
            order += 1

        for child in node.children:
            order = insert_group(child, group_id, order)
        return order

    return insert_group(compiled_root, None, 0)


def _create_status_core(group_id: int, nickname: str, content: str) -> None:
    with group_connection(group_id) as conn:
        if conn.execute(
            "SELECT 1 FROM entity_types WHERE type_key=?", (nickname,)
        ).fetchone():
            raise StatusError(f"模板“{nickname}”已存在")

        card_templates = _load_card_templates(conn)

        try:
            compiled = compile_status_template(content, card_templates)
        except StatusCompileError as e:
            raise StatusError(str(e)) from e

        cursor = conn.execute(
            "INSERT INTO entity_types (type_key, label, kind, created_at) "
            "VALUES (?, ?, 'status', ?)",
            (nickname, nickname, datetime.now().isoformat(timespec="seconds")),
        )
        _insert_status_tree(conn, cursor.lastrowid, compiled)


async def create_status_template(
    group_id: int, nickname: str, content: str
) -> None:
    """预编译并新建状态表模板；编译失败则整模板拒绝、不入库。"""
    await asyncio.to_thread(_create_status_core, group_id, nickname, content)


def _render_status_tree(
    conn, entity_type_id: int, parent_id, depth: int, lines: list
) -> None:
    rows = conn.execute(
        "SELECT id, label, field_type, value_type, bind_type, bind_expr "
        "FROM field_defs WHERE entity_type_id=? AND parent_id IS ? "
        "ORDER BY sort_order",
        (entity_type_id, parent_id),
    ).fetchall()
    for node_id, label, field_type, value_type, bind_type, bind_expr in rows:
        if field_type == "group":
            lines.append("#" * depth + label)
            _render_status_tree(conn, entity_type_id, node_id, depth + 1, lines)
            continue

        base = label.rstrip("：")
        if bind_type == "none":
            # 普通字段：非 str 显示声明类型，str 原样（带冒号）
            lines.append(
                f"{base}：{value_type}" if value_type in ("int", "float") else label
            )
        else:
            # 关联字段：还原 <关联> 表达式
            lines.append(f"{base}：<关联>{bind_expr}")


def _list_status_names_core(group_id: int) -> list[str]:
    with group_connection(group_id) as conn:
        rows = conn.execute(
            "SELECT label FROM entity_types WHERE kind='status' ORDER BY id"
        ).fetchall()
    return [row[0] for row in rows]


def _get_status_detail_core(group_id: int, nickname: str) -> tuple[str, list[str]]:
    with group_connection(group_id) as conn:
        row = conn.execute(
            "SELECT id, label FROM entity_types "
            "WHERE type_key=? AND kind='status'",
            (nickname,),
        ).fetchone()
        if not row:
            raise StatusError(f"状态表模板“{nickname}”不存在")
        entity_type_id, label = row
        lines: list[str] = []
        _render_status_tree(conn, entity_type_id, None, 1, lines)
    return label, lines


def _update_status_core(
    group_id: int, nickname: str, field_path: str, new_decl: str
) -> dict:
    with group_connection(group_id) as conn:
        row = conn.execute(
            "SELECT id FROM entity_types WHERE type_key=? AND kind='status'",
            (nickname,),
        ).fetchone()
        if not row:
            raise StatusError(f"状态表模板“{nickname}”不存在")
        entity_type_id = row[0]

        # 该状态表模板的字段树（用于定位，结构兼容 path_locator）
        def_rows = conn.execute(
            "SELECT id, parent_id, label, field_type, value_type "
            "FROM field_defs WHERE entity_type_id=?",
            (entity_type_id,),
        ).fetchall()
        nodes = {
            r[0]: {
                "parent_id": r[1],
                "label": r[2],
                "field_type": r[3],
                "value_type": r[4],
            }
            for r in def_rows
        }

        try:
            located = locate_field(nodes, field_path)
        except FieldPathError as e:
            raise StatusError(str(e)) from e

        target_id = located.node_id
        target_label = nodes[target_id]["label"]

        # 解析新声明（字段名保持不变），再重新预编译该字段
        try:
            new_field_decl = parse_status_declaration(new_decl, target_label)
            card_templates = _load_card_templates(conn)
            compiled = _compile_field(
                new_field_decl, CardTemplateIndex(card_templates)
            )
        except StatusCompileError as e:
            raise StatusError(str(e)) from e

        conn.execute(
            "UPDATE field_defs SET value_type=?, bind_type=?, bind_expr=?, "
            "bind_ast=? WHERE id=?",
            (
                compiled.value_type,
                compiled.bind_type,
                compiled.bind_expr,
                compiled.bind_ast,
                target_id,
            ),
        )

    return {
        "template": nickname,
        "field": ">".join(located.label_path),
        "value_type": compiled.value_type,
        "bind_type": compiled.bind_type,
    }


async def list_status_names(group_id: int) -> list[str]:
    """列出全部状态表模板昵称。"""
    return await asyncio.to_thread(_list_status_names_core, group_id)


async def get_status_detail(group_id: int, nickname: str) -> tuple[str, list[str]]:
    """查看状态表模板详情，返回 (模板名, 渲染行)。"""
    return await asyncio.to_thread(_get_status_detail_core, group_id, nickname)


async def update_status_field(
    group_id: int, nickname: str, field_path: str, new_decl: str
) -> dict:
    """定位字段并替换其定义（类型/关联），重新预编译通过才更新；仅管理员调用。"""
    return await asyncio.to_thread(
        _update_status_core, group_id, nickname, field_path, new_decl
    )


def _delete_status_core(group_id: int, nickname: str) -> None:
    with group_connection(group_id) as conn:
        row = conn.execute(
            "SELECT id FROM entity_types WHERE type_key=? AND kind='status'",
            (nickname,),
        ).fetchone()
        if not row:
            raise StatusError(f"状态表模板“{nickname}”不存在")
        entity_type_id = row[0]
        # 先删子表（外键），再删模板本身；状态表模板仅被自身字段引用
        conn.execute("DELETE FROM field_defs WHERE entity_type_id=?", (entity_type_id,))
        conn.execute("DELETE FROM records WHERE entity_type_id=?", (entity_type_id,))
        conn.execute("DELETE FROM entity_types WHERE id=?", (entity_type_id,))


async def delete_status_template(group_id: int, nickname: str) -> None:
    """删除状态表模板及其全部字段定义；仅管理员调用。"""
    await asyncio.to_thread(_delete_status_core, group_id, nickname)
