import asyncio
import json
from datetime import datetime

from plugins.robot_middleware.card_parser import FilledField
from plugins.robot_middleware.path_locator import locate_field
from plugins.robot_middleware.value_coerce import (
    ValueTypeError,
    coerce_value,
    format_value,
)
from .manager import group_connection


class CardError(Exception):
    """角色卡实例业务异常，消息可直接回复用户。"""


def _coerce(raw, value_type: str):
    """按字段声明类型转换，统一转为 CardError 向上抛出。"""
    try:
        return coerce_value(raw, value_type)
    except ValueTypeError as e:
        raise CardError(str(e)) from e


def _build_path_cache(nodes: dict) -> dict:
    """为每个节点缓存从根到其自身的标题 label 路径。"""
    paths: dict[int, list[str]] = {}

    def path_of(node_id):
        if node_id is None:
            return []
        if node_id in paths:
            return paths[node_id]
        node = nodes[node_id]
        paths[node_id] = path_of(node["parent_id"]) + [node["label"]]
        return paths[node_id]

    for node_id in nodes:
        path_of(node_id)
    return paths


def _match_fields(nodes: dict, paths: dict, filled: list[FilledField]) -> list[int]:
    matched_ids: list[int] = []
    for ff in filled:
        candidates = [
            nid
            for nid, node in nodes.items()
            if node["field_type"] == "text"
            and node["label"] == ff.field_key
            and paths.get(node["parent_id"], []) == ff.title_path
        ]
        location = "/".join(ff.title_path) if ff.title_path else "根目录"
        if not candidates:
            raise CardError(f"字段“{ff.field_key}”在 {location} 下不存在，请核对模板")
        if len(candidates) > 1:
            raise CardError(f"字段“{ff.field_key}”在 {location} 下匹配到多个定义，存在歧义")
        matched_ids.append(candidates[0])
    return matched_ids


def _build_data_tree(filled: list[FilledField], values: list) -> dict:
    tree: dict = {}
    for ff, val in zip(filled, values):
        cursor = tree
        for title in ff.title_path:
            cursor = cursor.setdefault(title, {})
        if ff.field_key in cursor:
            raise CardError(f"字段“{ff.field_key}”重复填写")
        cursor[ff.field_key] = val
    return tree


def _create_card_core(
    group_id: int, card_name: str, owner_hash: str, filled: list[FilledField]
) -> int:
    if not card_name:
        raise CardError("角色卡名不能为空")
    if not filled:
        raise CardError("角色卡内容为空，请按模板填写至少一个字段")

    with group_connection(group_id) as conn:
        rows = conn.execute(
            "SELECT id, entity_type_id, parent_id, label, field_type, value_type "
            "FROM field_defs"
        ).fetchall()
        nodes = {
            row[0]: {
                "entity_type_id": row[1],
                "parent_id": row[2],
                "label": row[3],
                "field_type": row[4],
                "value_type": row[5],
            }
            for row in rows
        }
        if not nodes:
            raise CardError("本群尚未定义角色卡模板，无法新建角色卡")

        paths = _build_path_cache(nodes)
        matched_ids = _match_fields(nodes, paths, filled)

        # 按各字段声明类型转换玩家填入的原始文本
        coerced_values = [
            _coerce(ff.value, nodes[nid]["value_type"])
            for ff, nid in zip(filled, matched_ids)
        ]

        entity_type_ids = {nodes[nid]["entity_type_id"] for nid in matched_ids}
        if len(entity_type_ids) > 1:
            raise CardError("填写内容跨越了多个角色卡模板，请在同一模板内填写")
        entity_type_id = next(iter(entity_type_ids))

        # 全覆盖校验：该模板内所有 text 字段必须全部填写
        required_ids = {
            nid
            for nid, node in nodes.items()
            if node["field_type"] == "text"
            and node["entity_type_id"] == entity_type_id
        }
        missing_ids = required_ids - set(matched_ids)
        if missing_ids:
            missing_labels = []
            for nid in sorted(missing_ids):
                parent_path = paths.get(nodes[nid]["parent_id"], [])
                location = "/".join(parent_path) if parent_path else "根目录"
                missing_labels.append(f"{location} 下的 {nodes[nid]['label']}")
            raise CardError(
                "角色卡字段未填写完整，缺少：" + "；".join(missing_labels)
            )

        if conn.execute(
            "SELECT 1 FROM records WHERE owner_hash=? AND is_deleted=0",
            (owner_hash,),
        ).fetchone():
            raise CardError("你在本群已有角色卡，当前规则为一人一卡，无法重复创建")

        if conn.execute(
            "SELECT 1 FROM records WHERE name=? AND is_deleted=0", (card_name,)
        ).fetchone():
            raise CardError(f"角色卡名“{card_name}”已存在")

        data_tree = _build_data_tree(filled, coerced_values)
        now = datetime.now().isoformat(timespec="seconds")
        cursor = conn.execute(
            "INSERT INTO records (entity_type_id, name, owner_hash, data, "
            "version, is_deleted, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 1, 0, ?, ?)",
            (
                entity_type_id,
                card_name,
                owner_hash,
                json.dumps(data_tree, ensure_ascii=False),
                now,
                now,
            ),
        )
        return cursor.lastrowid


async def create_card(
    group_id: int, card_name: str, owner_hash: str, filled: list[FilledField]
) -> int:
    """新建角色卡实例，返回记录 id。张数限制在本层控制，表结构不写死。"""
    return await asyncio.to_thread(
        _create_card_core, group_id, card_name, owner_hash, filled
    )


def _get_field_labels_core(group_id: int) -> set[str]:
    with group_connection(group_id) as conn:
        rows = conn.execute(
            "SELECT DISTINCT label FROM field_defs WHERE field_type='text'"
        ).fetchall()
    return {row[0] for row in rows if row[0]}


async def get_field_labels(group_id: int) -> set[str]:
    """群内全部文本字段的规范化名（带中文冒号），用于多行值的字段边界判定。"""
    return await asyncio.to_thread(_get_field_labels_core, group_id)


def _list_cards_core(group_id: int, owner_hash: str | None) -> list[dict]:
    sql = (
        "SELECT id, name, owner_hash FROM records WHERE is_deleted=0 ORDER BY id"
        if owner_hash is None
        else "SELECT id, name, owner_hash FROM records "
        "WHERE owner_hash=? AND is_deleted=0 ORDER BY id"
    )
    params = () if owner_hash is None else (owner_hash,)
    with group_connection(group_id) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [{"id": r[0], "name": r[1], "owner_hash": r[2]} for r in rows]


def _get_card_core(group_id: int, card_name: str) -> dict:
    with group_connection(group_id) as conn:
        row = conn.execute(
            "SELECT id, name, owner_hash, data FROM records "
            "WHERE name=? AND is_deleted=0",
            (card_name,),
        ).fetchone()
        if not row:
            raise CardError(f"角色卡“{card_name}”不存在")
        return {
            "id": row[0],
            "name": row[1],
            "owner_hash": row[2],
            "data": json.loads(row[3]),
        }


def _delete_card_core(group_id: int, card_name: str) -> None:
    with group_connection(group_id) as conn:
        row = conn.execute(
            "SELECT id FROM records WHERE name=? AND is_deleted=0", (card_name,)
        ).fetchone()
        if not row:
            raise CardError(f"角色卡“{card_name}”不存在")
        conn.execute("DELETE FROM records WHERE id=?", (row[0],))


def render_card_data(tree: dict, level: int = 1, lines: list | None = None) -> list[str]:
    """把嵌套 JSON 渲染回 标题/字段：值 的可读行。"""
    if lines is None:
        lines = []
    for key, value in tree.items():
        if isinstance(value, dict):
            lines.append("#" * level + key)
            render_card_data(value, level + 1, lines)
        else:
            lines.append(f"{key}{format_value(value)}")
    return lines


def _list_overview_core(
    group_id: int, template_name: str | None = None
) -> list[dict]:
    """按角色卡实例汇总：角色名、owner_hash、所用模板名/type_key。

    一人一卡前提下每个 owner 至多一行；template_name 可按模板名/type_key 过滤。
    """
    with group_connection(group_id) as conn:
        if template_name:
            exists = conn.execute(
                "SELECT 1 FROM entity_types WHERE kind='card' "
                "AND (label=? OR type_key=?)",
                (template_name, template_name),
            ).fetchone()
            if not exists:
                raise CardError(f"角色卡模板“{template_name}”不存在")

        sql = (
            "SELECT r.name, r.owner_hash, et.label, et.type_key "
            "FROM records r "
            "JOIN entity_types et ON et.id = r.entity_type_id "
            "WHERE et.kind='card' AND r.is_deleted=0"
        )
        params: list = []
        if template_name:
            sql += " AND (et.label=? OR et.type_key=?)"
            params.extend([template_name, template_name])
        sql += " ORDER BY et.id, r.id"
        rows = conn.execute(sql, params).fetchall()

    return [
        {
            "name": r[0],
            "owner_hash": r[1],
            "template_label": r[2],
            "template_key": r[3],
        }
        for r in rows
    ]


async def list_cards(group_id: int, owner_hash: str | None = None) -> list[dict]:
    """列角色卡；owner_hash 为 None 时列全群，否则只列该账号名下。"""
    return await asyncio.to_thread(_list_cards_core, group_id, owner_hash)


async def list_card_overview(
    group_id: int, template_name: str | None = None
) -> list[dict]:
    """按角色卡（可指定模板）汇总玩家与角色名，供 /玩家列表 使用。"""
    return await asyncio.to_thread(
        _list_overview_core, group_id, template_name
    )


async def get_card(group_id: int, card_name: str) -> dict:
    return await asyncio.to_thread(_get_card_core, group_id, card_name)


async def delete_card(group_id: int, card_name: str) -> None:
    await asyncio.to_thread(_delete_card_core, group_id, card_name)


def _update_card_core(
    group_id: int, card_name: str, user_path: str, new_value: str
) -> dict:
    with group_connection(group_id) as conn:
        row = conn.execute(
            "SELECT id, entity_type_id, data, version FROM records "
            "WHERE name=? AND is_deleted=0",
            (card_name,),
        ).fetchone()
        if not row:
            raise CardError(f"角色卡“{card_name}”不存在")
        record_id, entity_type_id, data_str, version = row

        def_rows = conn.execute(
            "SELECT id, entity_type_id, parent_id, label, field_type, value_type "
            "FROM field_defs"
        ).fetchall()
        nodes = {
            r[0]: {
                "entity_type_id": r[1],
                "parent_id": r[2],
                "label": r[3],
                "field_type": r[4],
                "value_type": r[5],
            }
            for r in def_rows
        }

        located = locate_field(nodes, user_path)
        if nodes[located.node_id]["entity_type_id"] != entity_type_id:
            raise CardError("目标字段不属于该角色卡所用模板")

        # 按目标字段声明类型转换新值
        coerced = _coerce(new_value, nodes[located.node_id]["value_type"])

        data = json.loads(data_str)
        cursor = data
        for key in located.label_path[:-1]:
            if key not in cursor or not isinstance(cursor[key], dict):
                raise CardError(f"角色卡数据结构异常，缺少目录 {key}")
            cursor = cursor[key]
        leaf = located.label_path[-1]
        if leaf not in cursor:
            raise CardError("角色卡数据结构异常，目标字段缺失")
        cursor[leaf] = coerced

        now = datetime.now().isoformat(timespec="seconds")
        conn.execute(
            "UPDATE records SET data=?, version=?, updated_at=? WHERE id=?",
            (
                json.dumps(data, ensure_ascii=False),
                version + 1,
                now,
                record_id,
            ),
        )

    return {
        "name": card_name,
        "field": ">".join(located.label_path),
        "value": format_value(coerced),
        "version": version + 1,
    }


async def update_card(
    group_id: int, card_name: str, user_path: str, new_value: str
) -> dict:
    """按字段路径修改角色卡单个字段，返回更新摘要。"""
    return await asyncio.to_thread(
        _update_card_core, group_id, card_name, user_path, new_value
    )
