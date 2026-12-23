"""物品模板数据层（entity_types.kind='item'）。

与状态表模板共用 entity_types / field_defs 表：

- 普通字段 bind_type='none'；
- 关联字段 bind_type='direct'/'computed'；
- 影响字段 bind_type='effect'，bind_expr/bind_ast 保存运算表达式。

``<影响>`` 在本层只做预编译入库，**不执行、不生成任何玩家数据**；触发求值
由后续需求接入。引用环境同时包含角色卡模板（kind='card'）与状态表模板
（kind='status'）。
"""

import asyncio
import json
from datetime import datetime

from plugins.robot_middleware.item_compiler import (
    EFFECT_MARKER,
    NO_CONSUME_MARKER,
    ItemCompileError,
    compile_free_item,
)
from .manager import group_connection


class ItemError(Exception):
    """物品模板业务异常，消息可直接回复用户。"""


def _load_ref_templates(conn) -> dict:
    """读取角色卡 + 状态表模板字段，组装成引用环境（按 type_key 索引）。"""
    rows = conn.execute(
        "SELECT et.type_key, fd.id, fd.parent_id, fd.label, fd.field_type, "
        "fd.value_type "
        "FROM entity_types et "
        "JOIN field_defs fd ON fd.entity_type_id = et.id "
        "WHERE et.kind IN ('card', 'status')"
    ).fetchall()

    templates: dict = {}
    for type_key, node_id, parent_id, label, field_type, value_type in rows:
        tpl = templates.setdefault(type_key, {"nodes": {}, "roots": []})
        tpl["nodes"][node_id] = {
            "parent_id": parent_id,
            "label": label,
            "field_type": field_type,
            "value_type": value_type,
        }

    for tpl in templates.values():
        tpl["roots"] = [
            nid for nid, node in tpl["nodes"].items() if node["parent_id"] is None
        ]
    return templates


def _insert_effect_fields(conn, entity_type_id: int, effects: list) -> None:
    """把预编译的 <影响> 表达式写入 field_defs（物品无标题层级，均为根级字段）。"""
    for order, cf in enumerate(effects):
        conn.execute(
            "INSERT INTO field_defs (entity_type_id, parent_id, label, field_type, "
            "value_type, bind_type, bind_expr, bind_ast, sort_order) "
            "VALUES (?, NULL, ?, 'text', ?, ?, ?, ?, ?)",
            (
                entity_type_id,
                cf.label,
                cf.value_type,
                cf.bind_type,
                cf.bind_expr,
                cf.bind_ast,
                order,
            ),
        )


def _kind_label(kind: str) -> str:
    return {"card": "角色卡模板", "status": "状态表模板", "item": "物品"}.get(
        kind, "模板"
    )


def _create_one(conn, name: str, content: str, ref_templates: dict) -> int:
    """创建单个自由描述物品，返回 <影响> 条数。

    正文整体存入 raw_content；只有独立成行的 <影响>/<不消耗> 被解析，
    普通描述不做字段/类型/关联编译。
    """
    row = conn.execute(
        "SELECT kind FROM entity_types WHERE type_key=?", (name,)
    ).fetchone()
    if row:
        raise ItemError(f"名称“{name}”已被{_kind_label(row[0])}占用（三类共用命名空间）")

    try:
        flags, effects = compile_free_item(content, ref_templates)
    except ItemCompileError as e:
        raise ItemError(str(e)) from e

    cursor = conn.execute(
        "INSERT INTO entity_types "
        "(type_key, label, kind, flags, raw_content, created_at) "
        "VALUES (?, ?, 'item', ?, ?, ?)",
        (
            name,
            name,
            json.dumps(flags, ensure_ascii=False),
            content,
            datetime.now().isoformat(timespec="seconds"),
        ),
    )
    _insert_effect_fields(conn, cursor.lastrowid, effects)
    return len(effects)


def _create_items_core(
    group_id: int, segments: list[tuple[str, str]]
) -> dict:
    created: list[str] = []
    failed: list[tuple[str, str]] = []

    # 每个物品独立事务：单个编译/写入失败不影响其他物品
    for name, content in segments:
        with group_connection(group_id) as conn:
            try:
                ref_templates = _load_ref_templates(conn)
                _create_one(conn, name, content, ref_templates)
                created.append(name)
            except ItemError as e:
                failed.append((name, str(e)))

    return {"created": created, "failed": failed}


def _render_item_tree(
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
            _render_item_tree(
                conn, entity_type_id, node_id, depth + 1, lines
            )
            continue

        base = label.rstrip("：")
        if bind_type == "none":
            lines.append(
                f"{base}：{value_type}" if value_type in ("int", "float") else label
            )
        elif bind_type == "effect":
            lines.append(f"{base}：{EFFECT_MARKER}{bind_expr}")
        else:
            lines.append(f"{base}：<关联>{bind_expr}")


def _list_items_core(group_id: int) -> list[str]:
    with group_connection(group_id) as conn:
        rows = conn.execute(
            "SELECT label FROM entity_types WHERE kind='item' ORDER BY id"
        ).fetchall()
    return [row[0] for row in rows]


def _get_item_detail_core(group_id: int, name: str) -> tuple[str, list[str]]:
    with group_connection(group_id) as conn:
        row = conn.execute(
            "SELECT id, label, flags, raw_content FROM entity_types "
            "WHERE type_key=? AND kind='item'",
            (name,),
        ).fetchone()
        if not row:
            raise ItemError(f"物品“{name}”不存在")
        entity_type_id, label, flags_raw, raw_content = row
        flags = json.loads(flags_raw) if flags_raw else []

        if raw_content is not None:
            # 新模型：描述原文（含 <影响>/<不消耗> 行）整体保存，原样回显
            return label, raw_content.splitlines()

        # 兼容旧版字段树物品（raw_content 为空）：由 field_defs 还原
        lines: list[str] = []
        _render_item_tree(conn, entity_type_id, None, 1, lines)
        if "no_consume" in flags:
            lines.append(NO_CONSUME_MARKER)
    return label, lines


def _replace_item_core(group_id: int, name: str, content: str) -> dict:
    """用完整新内容整体覆盖物品：预编译 <影响> 通过后替换原文、标记与效果行。

    保留 entity_types 行 id（物品集 item_set_items.item_id 引用不断），
    物品名/type_key 不变；物品不产生 records，故无需处理玩家数据。
    """
    with group_connection(group_id) as conn:
        row = conn.execute(
            "SELECT id FROM entity_types WHERE type_key=? AND kind='item'",
            (name,),
        ).fetchone()
        if not row:
            raise ItemError(f"物品“{name}”不存在")
        entity_type_id = row[0]

        ref_templates = _load_ref_templates(conn)
        try:
            # 先编译：失败则直接抛出，旧原文/效果/标记原样保留（未执行写操作）
            flags, effects = compile_free_item(content, ref_templates)
        except ItemCompileError as e:
            raise ItemError(str(e)) from e

        conn.execute(
            "UPDATE entity_types SET flags=?, raw_content=? WHERE id=?",
            (json.dumps(flags, ensure_ascii=False), content, entity_type_id),
        )
        conn.execute(
            "DELETE FROM field_defs WHERE entity_type_id=?",
            (entity_type_id,),
        )
        _insert_effect_fields(conn, entity_type_id, effects)

    return {
        "item": name,
        "fields": len(effects),
        "flags": flags,
    }


def _delete_one(conn, name: str) -> None:
    row = conn.execute(
        "SELECT id FROM entity_types WHERE type_key=? AND kind='item'",
        (name,),
    ).fetchone()
    if not row:
        raise ItemError(f"物品“{name}”不存在")
    entity_type_id = row[0]
    conn.execute(
        "DELETE FROM field_defs WHERE entity_type_id=?", (entity_type_id,)
    )
    conn.execute("DELETE FROM records WHERE entity_type_id=?", (entity_type_id,))
    # 清理所有物品集中对该物品的引用（外键未配 ON DELETE CASCADE，显式删除）
    conn.execute(
        "DELETE FROM item_set_items WHERE item_id=?", (entity_type_id,)
    )
    conn.execute("DELETE FROM entity_types WHERE id=?", (entity_type_id,))


def _delete_items_core(group_id: int, names: list[str]) -> dict:
    deleted: list[str] = []
    failed: list[tuple[str, str]] = []

    for name in names:
        with group_connection(group_id) as conn:
            try:
                _delete_one(conn, name)
                deleted.append(name)
            except ItemError as e:
                failed.append((name, str(e)))

    return {"deleted": deleted, "failed": failed}


# ---------------------------------------------------------------------------
# 异步接口
# ---------------------------------------------------------------------------

async def create_items(
    group_id: int, segments: list[tuple[str, str]]
) -> dict:
    """批量新增物品定义；每个物品独立事务，返回 created/failed。仅管理员调用。"""
    return await asyncio.to_thread(_create_items_core, group_id, segments)


async def list_items(group_id: int) -> list[str]:
    return await asyncio.to_thread(_list_items_core, group_id)


async def get_item_detail(group_id: int, name: str) -> tuple[str, list[str]]:
    return await asyncio.to_thread(_get_item_detail_core, group_id, name)


async def replace_item(group_id: int, name: str, content: str) -> dict:
    """用完整定义整体覆盖物品（字段与 <不消耗> 等标记全部以新内容为准）。"""
    return await asyncio.to_thread(_replace_item_core, group_id, name, content)


async def delete_items(group_id: int, names: list[str]) -> dict:
    """批量删除物品定义；每个名称独立事务，返回 deleted/failed。仅管理员调用。"""
    return await asyncio.to_thread(_delete_items_core, group_id, names)
