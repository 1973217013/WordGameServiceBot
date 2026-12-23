"""从群库抽取面向用户的 CSV 数据集。

只导业务数据：角色卡、状态表、背包、物品、物品集、自由卡片与集合；
``game`` / ``field_defs`` / ``battle_maps`` 等给程序看的表不导出。
所有查询只读，使用独立连接，不经过 ``group_connection``，因此不会触发审计。

输出为 :class:`CsvTable`（文件名 + 中文表头 + 行），由 builder 落盘。
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field

from common.db.manager import get_db_path
from .flatten import flatten_json

# 物品 flags 是程序枚举，导出时转成用户在指令里使用的中文标记。
FLAG_LABELS = {
    "no_consume": "不消耗",
}


@dataclass
class CsvTable:
    file_name: str
    headers: list[str]
    rows: list[list[str]] = field(default_factory=list)


def _loads(text, default):
    try:
        return json.loads(text) if text else default
    except (TypeError, json.JSONDecodeError):
        return default


def _wide_records(
    conn: sqlite3.Connection,
    kind: str,
    name_header: str,
    file_name: str,
) -> CsvTable:
    """角色卡 / 状态表共用：自定义字段取并集做宽表列，按首次出现排序。"""
    meta_headers = [
        "记录ID",
        name_header,
        "持有者MD5",
        "模板",
        "版本",
        "创建时间",
        "更新时间",
    ]
    rows_raw = conn.execute(
        """
        SELECT r.id, r.name, r.owner_hash, et.label, r.version,
               r.created_at, r.updated_at, r.data
        FROM records r
        JOIN entity_types et ON et.id = r.entity_type_id
        WHERE et.kind = ? AND r.is_deleted = 0
        ORDER BY et.id, r.id
        """,
        (kind,),
    ).fetchall()

    ordered_keys: list[str] = []
    flat_rows: list[tuple[list, dict[str, str]]] = []
    seen: set[str] = set()

    for row in rows_raw:
        record_id, name, owner_hash, template, version, created, updated, data_str = row
        flat = flatten_json(_loads(data_str, {}))
        for key in flat:
            if key not in seen:
                seen.add(key)
                ordered_keys.append(key)
        meta = [
            str(record_id),
            name or "",
            owner_hash or "",
            template or "",
            str(version if version is not None else ""),
            created or "",
            updated or "",
        ]
        flat_rows.append((meta, flat))

    headers = meta_headers + ordered_keys
    rows = []
    for meta, flat in flat_rows:
        rows.append(meta + [flat.get(key, "") for key in ordered_keys])

    return CsvTable(file_name=file_name, headers=headers, rows=rows)


def _bags(conn: sqlite3.Connection) -> CsvTable:
    """背包宽表：每个持有者一行，物品名动态取并集作为数量列。

    不依赖物品定义表、不写死任何物品名；列顺序按物品在背包数据中首次出现。
    未持有物品的单元格留空（区别于库存中真实存在的数量 0）。
    """
    rows = conn.execute(
        "SELECT owner_hash, data, updated_at FROM bags ORDER BY id"
    ).fetchall()

    owners: list[tuple[str, dict, str]] = []
    item_order: list[str] = []
    seen: set[str] = set()

    for owner_hash, data_str, updated_at in rows:
        data = _loads(data_str, {})
        items = data.get("items", {}) if isinstance(data, dict) else {}
        if not isinstance(items, dict):
            items = {}
        owners.append((owner_hash or "", items, updated_at or ""))
        for item_name in items:
            name = str(item_name)
            if name not in seen:
                seen.add(name)
                item_order.append(name)

    headers = ["持有者MD5", *item_order, "更新时间"]
    table = CsvTable("背包.csv", headers)
    for owner_hash, items, updated_at in owners:
        values = []
        for item_name in item_order:
            if item_name in items:
                count = items[item_name]
                values.append("" if count is None else str(count))
            else:
                values.append("")
        table.rows.append([owner_hash, *values, updated_at])
    return table


def _items(conn: sqlite3.Connection) -> CsvTable:
    table = CsvTable(
        "物品.csv", ["物品名", "标记", "原始内容", "创建时间"]
    )
    rows = conn.execute(
        """
        SELECT label, flags, raw_content, created_at
        FROM entity_types
        WHERE kind = 'item'
        ORDER BY id
        """
    ).fetchall()
    for name, flags_str, raw_content, created_at in rows:
        flags = _loads(flags_str, [])
        if isinstance(flags, list):
            flag_text = "、".join(
                FLAG_LABELS.get(str(flag), str(flag)) for flag in flags
            )
        else:
            flag_text = ""
        table.rows.append(
            [name or "", flag_text, raw_content or "", created_at or ""]
        )
    return table


def _item_sets(conn: sqlite3.Connection) -> CsvTable:
    table = CsvTable(
        "物品集.csv", ["集合名", "物品名", "排序"]
    )
    rows = conn.execute(
        """
        SELECT s.name, et.label, COALESCE(i.sort_order, 0)
        FROM item_sets s
        LEFT JOIN item_set_items i ON i.set_id = s.id
        LEFT JOIN entity_types et ON et.id = i.item_id
        ORDER BY s.id, i.sort_order, i.id
        """
    ).fetchall()
    for set_name, item_name, sort_order in rows:
        table.rows.append(
            [set_name or "", item_name or "", str(sort_order)]
        )
    return table


def _note_cards(conn: sqlite3.Connection) -> CsvTable:
    table = CsvTable(
        "卡片.csv",
        ["卡片名", "正文", "创建者MD5", "创建时间", "更新时间"],
    )
    rows = conn.execute(
        """
        SELECT name, content, owner_hash, created_at, updated_at
        FROM note_cards
        ORDER BY id
        """
    ).fetchall()
    for row in rows:
        table.rows.append([value or "" for value in row])
    return table


def _card_collections(conn: sqlite3.Connection) -> CsvTable:
    table = CsvTable(
        "卡片集合.csv", ["集合名", "创建者MD5", "创建时间"]
    )
    rows = conn.execute(
        "SELECT name, owner_hash, created_at FROM card_collections ORDER BY id"
    ).fetchall()
    for row in rows:
        table.rows.append([value or "" for value in row])
    return table


def _collection_items(conn: sqlite3.Connection) -> CsvTable:
    table = CsvTable(
        "集合条目.csv", ["集合名", "卡片名", "排序"]
    )
    rows = conn.execute(
        """
        SELECT c.name, n.name, COALESCE(i.sort_order, 0)
        FROM card_collection_items i
        JOIN card_collections c ON c.id = i.collection_id
        JOIN note_cards n ON n.id = i.card_id
        ORDER BY c.id, i.sort_order, i.id
        """
    ).fetchall()
    for collection_name, card_name, sort_order in rows:
        table.rows.append(
            [collection_name or "", card_name or "", str(sort_order)]
        )
    return table


def extract_all(group_id: int) -> list[CsvTable]:
    """读取整个群库并返回固定顺序的 CSV 数据集；空表也保留中文表头。"""
    conn = sqlite3.connect(get_db_path(group_id))
    try:
        return [
            _wide_records(conn, "card", "卡名", "角色卡.csv"),
            _wide_records(conn, "status", "状态表名", "状态表.csv"),
            _bags(conn),
            _items(conn),
            _item_sets(conn),
            _note_cards(conn),
            _card_collections(conn),
            _collection_items(conn),
        ]
    finally:
        conn.close()
