"""物品集数据层。

物品集是**纯名称集合**（像文件夹），没有模板与字段：

- ``item_sets``：集合本身，集名群内唯一；
- ``item_set_items``：集合与物品定义（entity_types, kind='item'）的关联，
  ``UNIQUE(set_id, item_id)`` 保证同一物品在集合内不重复。

抽取只返回随机物品名，不发放、不扣减、不写玩家数据。物品定义被删除时由
``item_repo`` 显式清理关联行（外键未配 ON DELETE CASCADE）。
"""

import asyncio
import random
from datetime import datetime

from .manager import group_connection


class ItemSetError(Exception):
    """物品集业务异常，消息可直接回复用户。"""


def _require_set_id(conn, name: str) -> int:
    row = conn.execute(
        "SELECT id FROM item_sets WHERE name=?", (name,)
    ).fetchone()
    if not row:
        raise ItemSetError(f"物品集“{name}”不存在")
    return row[0]


def _create_set_core(group_id: int, name: str) -> None:
    with group_connection(group_id) as conn:
        row = conn.execute(
            "SELECT 1 FROM item_sets WHERE name=?", (name,)
        ).fetchone()
        if row:
            raise ItemSetError(f"物品集“{name}”已存在（物品集之间不可重名）")
        conn.execute(
            "INSERT INTO item_sets (name, created_at) VALUES (?, ?)",
            (name, datetime.now().isoformat(timespec="seconds")),
        )


def _list_sets_core(group_id: int) -> list[str]:
    with group_connection(group_id) as conn:
        rows = conn.execute(
            "SELECT name FROM item_sets ORDER BY id"
        ).fetchall()
    return [row[0] for row in rows]


def _get_detail_core(group_id: int, name: str) -> tuple[str, list[str]]:
    with group_connection(group_id) as conn:
        set_id = _require_set_id(conn, name)
        rows = conn.execute(
            "SELECT et.type_key FROM item_set_items isi "
            "JOIN entity_types et ON et.id = isi.item_id "
            "WHERE isi.set_id=? ORDER BY isi.sort_order, isi.id",
            (set_id,),
        ).fetchall()
    return name, [row[0] for row in rows]


def _delete_one_set(conn, name: str) -> None:
    set_id = _require_set_id(conn, name)
    conn.execute("DELETE FROM item_set_items WHERE set_id=?", (set_id,))
    conn.execute("DELETE FROM item_sets WHERE id=?", (set_id,))


def _delete_sets_core(group_id: int, names: list[str]) -> dict:
    deleted: list[str] = []
    failed: list[tuple[str, str]] = []
    for name in names:
        with group_connection(group_id) as conn:
            try:
                _delete_one_set(conn, name)
                deleted.append(name)
            except ItemSetError as e:
                failed.append((name, str(e)))
    return {"deleted": deleted, "failed": failed}


def _add_items_core(group_id: int, set_name: str, item_names: list[str]) -> dict:
    added: list[str] = []
    existed: list[str] = []
    failed: list[tuple[str, str]] = []

    with group_connection(group_id) as conn:
        set_id = _require_set_id(conn, set_name)
        order = conn.execute(
            "SELECT COALESCE(MAX(sort_order), 0) FROM item_set_items WHERE set_id=?",
            (set_id,),
        ).fetchone()[0]

        for item_name in item_names:
            row = conn.execute(
                "SELECT id FROM entity_types WHERE type_key=? AND kind='item'",
                (item_name,),
            ).fetchone()
            if not row:
                failed.append((item_name, "物品不存在，请先用 /新增物品 创建"))
                continue

            item_id = row[0]
            dup = conn.execute(
                "SELECT 1 FROM item_set_items WHERE set_id=? AND item_id=?",
                (set_id, item_id),
            ).fetchone()
            if dup:
                existed.append(item_name)
                continue

            order += 1
            conn.execute(
                "INSERT INTO item_set_items (set_id, item_id, sort_order) "
                "VALUES (?, ?, ?)",
                (set_id, item_id, order),
            )
            added.append(item_name)

    return {"added": added, "existed": existed, "failed": failed}


def _remove_items_core(
    group_id: int, set_name: str, item_names: list[str]
) -> dict:
    removed: list[str] = []
    missing: list[tuple[str, str]] = []

    with group_connection(group_id) as conn:
        set_id = _require_set_id(conn, set_name)
        for item_name in item_names:
            cursor = conn.execute(
                "DELETE FROM item_set_items WHERE set_id=? AND item_id=("
                "SELECT id FROM entity_types WHERE type_key=? AND kind='item')",
                (set_id, item_name),
            )
            if cursor.rowcount and cursor.rowcount > 0:
                removed.append(item_name)
            else:
                missing.append((item_name, "物品不存在或不在该物品集中"))

    return {"removed": removed, "missing": missing}


def _draw_core(
    group_id: int, set_name: str, count: int, replace: bool
) -> list[str]:
    with group_connection(group_id) as conn:
        set_id = _require_set_id(conn, set_name)
        rows = conn.execute(
            "SELECT et.type_key FROM item_set_items isi "
            "JOIN entity_types et ON et.id = isi.item_id "
            "WHERE isi.set_id=? ORDER BY isi.sort_order, isi.id",
            (set_id,),
        ).fetchall()

    pool = [row[0] for row in rows]
    if not pool:
        raise ItemSetError(f"物品集“{set_name}”是空的，先 /增添物品 加入物品")

    if replace:
        # 有放回：数量可超过集合大小，允许重复结果
        return random.choices(pool, k=count)

    # 无放回：请求数超过池大小时只取全部，超出部分直接丢弃
    take = min(count, len(pool))
    return random.sample(pool, take)


# ---------------------------------------------------------------------------
# 异步接口
# ---------------------------------------------------------------------------

async def create_set(group_id: int, name: str) -> None:
    await asyncio.to_thread(_create_set_core, group_id, name)


async def list_sets(group_id: int) -> list[str]:
    return await asyncio.to_thread(_list_sets_core, group_id)


async def get_set_detail(group_id: int, name: str) -> tuple[str, list[str]]:
    return await asyncio.to_thread(_get_detail_core, group_id, name)


async def delete_sets(group_id: int, names: list[str]) -> dict:
    return await asyncio.to_thread(_delete_sets_core, group_id, names)


async def add_items(group_id: int, set_name: str, item_names: list[str]) -> dict:
    return await asyncio.to_thread(
        _add_items_core, group_id, set_name, item_names
    )


async def remove_items(
    group_id: int, set_name: str, item_names: list[str]
) -> dict:
    return await asyncio.to_thread(
        _remove_items_core, group_id, set_name, item_names
    )


async def draw_items(
    group_id: int, set_name: str, count: int, replace: bool
) -> list[str]:
    return await asyncio.to_thread(
        _draw_core, group_id, set_name, count, replace
    )
