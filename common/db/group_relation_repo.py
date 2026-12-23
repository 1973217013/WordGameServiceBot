"""父子群映射持久化：``data/global.db`` 里的 ``group_parent``。

子群不建业务库，只在全局库存一条指向父群的路由关系；因此这张表和私聊
群卡 ``user_group_binding`` 一样属于跨租户元数据，不能放进任何群库。

第一版只允许一层父子关系（父群自身不能也是子群），但存储层不强制递归
约束，层级校验放在业务层，便于以后调整策略。
"""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime

from common.db.binding_repo import get_db_path

PARENT_TABLE = """
CREATE TABLE IF NOT EXISTS group_parent (
    child_group_id INTEGER PRIMARY KEY,
    parent_group_id INTEGER NOT NULL,
    bound_by INTEGER NOT NULL,
    bound_at TEXT NOT NULL
)
"""

PARENT_INDEX = """
CREATE INDEX IF NOT EXISTS idx_group_parent_parent
ON group_parent(parent_group_id)
"""

_COLUMNS = "child_group_id, parent_group_id, bound_by, bound_at"


def now_str() -> str:
    return datetime.now().isoformat(timespec="milliseconds")


def _connect() -> sqlite3.Connection:
    path = get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute(PARENT_TABLE)
    conn.execute(PARENT_INDEX)
    return conn


def _row_to_dict(row) -> dict | None:
    if row is None:
        return None
    return {
        "child_group_id": int(row[0]),
        "parent_group_id": int(row[1]),
        "bound_by": int(row[2]),
        "bound_at": row[3],
    }


def _get_parent_core(child_group_id: int) -> int | None:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT parent_group_id FROM group_parent WHERE child_group_id=?",
            (int(child_group_id),),
        ).fetchone()
    finally:
        conn.close()
    return int(row[0]) if row else None


def _get_relation_core(child_group_id: int) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute(
            f"SELECT {_COLUMNS} FROM group_parent WHERE child_group_id=?",
            (int(child_group_id),),
        ).fetchone()
    finally:
        conn.close()
    return _row_to_dict(row)


def _upsert_core(
    child_group_id: int,
    parent_group_id: int,
    bound_by: int,
    bound_at: str,
) -> dict:
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO group_parent "
            "(child_group_id, parent_group_id, bound_by, bound_at) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(child_group_id) DO UPDATE SET "
            "parent_group_id=excluded.parent_group_id, "
            "bound_by=excluded.bound_by, bound_at=excluded.bound_at",
            (
                int(child_group_id),
                int(parent_group_id),
                int(bound_by),
                bound_at,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return {
        "child_group_id": int(child_group_id),
        "parent_group_id": int(parent_group_id),
        "bound_by": int(bound_by),
        "bound_at": bound_at,
    }


def _delete_core(child_group_id: int) -> int:
    conn = _connect()
    try:
        cur = conn.execute(
            "DELETE FROM group_parent WHERE child_group_id=?",
            (int(child_group_id),),
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


async def get_parent_id(child_group_id: int) -> int | None:
    return await asyncio.to_thread(_get_parent_core, child_group_id)


async def get_relation(child_group_id: int) -> dict | None:
    return await asyncio.to_thread(_get_relation_core, child_group_id)


async def upsert_relation(
    child_group_id: int,
    parent_group_id: int,
    bound_by: int,
    bound_at: str | None = None,
) -> dict:
    return await asyncio.to_thread(
        _upsert_core,
        child_group_id,
        parent_group_id,
        bound_by,
        bound_at or now_str(),
    )


async def delete_relation(child_group_id: int) -> int:
    return await asyncio.to_thread(_delete_core, child_group_id)


def _count_children_core(parent_group_id: int) -> int:
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM group_parent WHERE parent_group_id=?",
            (int(parent_group_id),),
        ).fetchone()
    finally:
        conn.close()
    return int(row[0]) if row else 0


def _list_children_core(parent_group_id: int) -> list[int]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT child_group_id FROM group_parent "
            "WHERE parent_group_id=? ORDER BY child_group_id",
            (int(parent_group_id),),
        ).fetchall()
    finally:
        conn.close()
    return [int(row[0]) for row in rows]


def _delete_by_parent_core(parent_group_id: int) -> int:
    conn = _connect()
    try:
        cur = conn.execute(
            "DELETE FROM group_parent WHERE parent_group_id=?",
            (int(parent_group_id),),
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


async def count_children(parent_group_id: int) -> int:
    return await asyncio.to_thread(_count_children_core, parent_group_id)


async def list_children(parent_group_id: int) -> list[int]:
    return await asyncio.to_thread(_list_children_core, parent_group_id)


async def delete_relations_by_parent(parent_group_id: int) -> int:
    return await asyncio.to_thread(_delete_by_parent_core, parent_group_id)
