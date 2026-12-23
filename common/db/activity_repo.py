"""群活跃时间的全局持久化。

父子群共用父群数据域，因此活跃记录也以“数据群/父群号”为主键：子群或父群
任意一处响应命令，都刷新同一行。未初始化群没有群库，也需要在全局库记录
最后命令时间，才能执行 30 天未活跃退群。
"""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime

from common.db.binding_repo import get_db_path

ACTIVITY_TABLE = """
CREATE TABLE IF NOT EXISTS group_activity (
    group_id INTEGER PRIMARY KEY,
    last_command_at TEXT NOT NULL,
    inactive_warned_at TEXT,
    created_at TEXT NOT NULL
)
"""

ACTIVITY_TIME_INDEX = """
CREATE INDEX IF NOT EXISTS idx_group_activity_last_command
ON group_activity(last_command_at)
"""

_COLUMNS = "group_id, last_command_at, inactive_warned_at, created_at"


def now_str() -> str:
    return datetime.now().isoformat(timespec="milliseconds")


def _connect() -> sqlite3.Connection:
    path = get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute(ACTIVITY_TABLE)
    conn.execute(ACTIVITY_TIME_INDEX)
    return conn


def _row_to_dict(row) -> dict:
    return {
        "group_id": int(row[0]),
        "last_command_at": row[1],
        "inactive_warned_at": row[2],
        "created_at": row[3],
    }


def _touch_core(group_id: int, at: str) -> None:
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO group_activity
                (group_id, last_command_at, inactive_warned_at, created_at)
            VALUES (?, ?, NULL, ?)
            ON CONFLICT(group_id) DO UPDATE SET
                last_command_at=excluded.last_command_at,
                inactive_warned_at=NULL
            """,
            (int(group_id), at, at),
        )
        conn.commit()
    finally:
        conn.close()


def _backfill_core(group_ids: list[int], at: str) -> int:
    if not group_ids:
        return 0
    conn = _connect()
    try:
        conn.executemany(
            """
            INSERT OR IGNORE INTO group_activity
                (group_id, last_command_at, inactive_warned_at, created_at)
            VALUES (?, ?, NULL, ?)
            """,
            [(int(gid), at, at) for gid in group_ids],
        )
        conn.commit()
        return conn.total_changes
    finally:
        conn.close()


def _list_core() -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM group_activity ORDER BY group_id"
        ).fetchall()
        return [_row_to_dict(row) for row in rows]
    finally:
        conn.close()


def _mark_warned_core(group_id: int, at: str) -> None:
    conn = _connect()
    try:
        conn.execute(
            "UPDATE group_activity SET inactive_warned_at=? WHERE group_id=?",
            (at, int(group_id)),
        )
        conn.commit()
    finally:
        conn.close()


def _delete_core(group_id: int) -> None:
    conn = _connect()
    try:
        conn.execute(
            "DELETE FROM group_activity WHERE group_id=?", (int(group_id),)
        )
        conn.commit()
    finally:
        conn.close()


async def touch_activity(group_id: int, at: str | None = None) -> None:
    await asyncio.to_thread(_touch_core, int(group_id), at or now_str())


async def backfill_known_groups(
    group_ids: list[int], at: str | None = None
) -> int:
    return await asyncio.to_thread(
        _backfill_core, [int(gid) for gid in group_ids], at or now_str()
    )


async def list_activity() -> list[dict]:
    return await asyncio.to_thread(_list_core)


async def mark_warned(group_id: int, at: str | None = None) -> None:
    await asyncio.to_thread(_mark_warned_core, int(group_id), at or now_str())


async def delete_activity(group_id: int) -> None:
    await asyncio.to_thread(_delete_core, int(group_id))
