import asyncio
from datetime import datetime

from plugins.robot_middleware.template_parser import (
    TemplateParseError,
    parse_template,
)
from .manager import group_connection


class TemplateError(Exception):
    """角色卡模板业务异常，消息可直接回复用户。"""


def _insert_tree(conn, entity_type_id: int, schema_nodes: list) -> int:
    sort_order = 0

    def insert_group(node, parent_id, order: int) -> int:
        cursor = conn.execute(
            "INSERT INTO field_defs (entity_type_id, parent_id, label, field_type, sort_order) "
            "VALUES (?, ?, ?, 'group', ?)",
            (entity_type_id, parent_id, node.title, order),
        )
        group_id = cursor.lastrowid
        order += 1
        for declared in node.fields:
            conn.execute(
                "INSERT INTO field_defs (entity_type_id, parent_id, label, field_type, "
                "value_type, sort_order) "
                "VALUES (?, ?, ?, 'text', ?, ?)",
                (
                    entity_type_id,
                    group_id,
                    declared.label,
                    declared.value_type,
                    order,
                ),
            )
            order += 1
        for child in node.children:
            order = insert_group(child, group_id, order)
        return order

    for node in schema_nodes:
        sort_order = insert_group(node, None, sort_order)
    return sort_order


def _create_core(group_id: int, nickname: str, content: str) -> None:
    with group_connection(group_id) as conn:
        if conn.execute(
            "SELECT 1 FROM entity_types WHERE type_key=?", (nickname,)
        ).fetchone():
            raise TemplateError(f"角色卡模板“{nickname}”已存在")
        try:
            tree = parse_template(content)
        except TemplateParseError as e:
            raise TemplateError(str(e)) from e
        cursor = conn.execute(
            "INSERT INTO entity_types (type_key, label, created_at) VALUES (?, ?, ?)",
            (nickname, nickname, datetime.now().isoformat(timespec="seconds")),
        )
        _insert_tree(conn, cursor.lastrowid, tree)


def _delete_core(group_id: int, nickname: str) -> None:
    with group_connection(group_id) as conn:
        row = conn.execute(
            "SELECT id FROM entity_types WHERE type_key=?", (nickname,)
        ).fetchone()
        if not row:
            raise TemplateError(f"角色卡模板“{nickname}”不存在")
        entity_type_id = row[0]
        conn.execute("DELETE FROM field_defs WHERE entity_type_id=?", (entity_type_id,))
        conn.execute("DELETE FROM records WHERE entity_type_id=?", (entity_type_id,))
        conn.execute("DELETE FROM entity_types WHERE id=?", (entity_type_id,))


def _list_names_core(group_id: int) -> list[str]:
    with group_connection(group_id) as conn:
        rows = conn.execute("SELECT label FROM entity_types ORDER BY id").fetchall()
    return [row[0] for row in rows]


def _render_tree(conn, entity_type_id: int, parent_id, depth: int, lines: list) -> None:
    rows = conn.execute(
        "SELECT id, label, field_type FROM field_defs "
        "WHERE entity_type_id=? AND parent_id IS ? ORDER BY sort_order",
        (entity_type_id, parent_id),
    ).fetchall()
    for node_id, label, field_type in rows:
        if field_type == "group":
            lines.append("#" * depth + label)
            _render_tree(conn, entity_type_id, node_id, depth + 1, lines)
        else:
            lines.append(label)


def _get_detail_core(group_id: int, nickname: str) -> tuple[str, list[str]]:
    with group_connection(group_id) as conn:
        row = conn.execute(
            "SELECT id, label FROM entity_types WHERE type_key=?", (nickname,)
        ).fetchone()
        if not row:
            raise TemplateError(f"角色卡模板“{nickname}”不存在")
        entity_type_id, label = row
        lines: list[str] = []
        _render_tree(conn, entity_type_id, None, 1, lines)
    return label, lines


async def create_template(group_id: int, nickname: str, content: str) -> None:
    await asyncio.to_thread(_create_core, group_id, nickname, content)


async def delete_template(group_id: int, nickname: str) -> None:
    await asyncio.to_thread(_delete_core, group_id, nickname)


async def list_template_names(group_id: int) -> list[str]:
    return await asyncio.to_thread(_list_names_core, group_id)


async def get_template_detail(group_id: int, nickname: str) -> tuple[str, list[str]]:
    return await asyncio.to_thread(_get_detail_core, group_id, nickname)
