"""私聊群卡持久化：``data/global.db`` 里的 ``user_group_binding``。

与群库（``data/groups/<gid>.db``）完全分离：群卡是“跨群”的会话指针，
放进任一租户库都不合适，后续的跨群审计、定时清理也需要一个全局落点。

- 一人一行（``user_id`` 主键），重复绑定即覆盖；
- ``is_admin`` 只是**上次校验结果**的快照，真正判权限前会按 TTL 刷新
  （见 ``common.binding``），这里不负责正确性；
- 只做存储，不含缓存与 NoneBot 依赖，便于离线单测。
"""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime
from pathlib import Path

from common.config import PROJECT_ROOT

GLOBAL_DB_PATH = PROJECT_ROOT / "data" / "global.db"

BINDING_TABLE = """
CREATE TABLE IF NOT EXISTS user_group_binding (
    user_id INTEGER PRIMARY KEY,
    group_id INTEGER NOT NULL,
    group_name TEXT NOT NULL DEFAULT '',
    game_type TEXT NOT NULL DEFAULT '',
    is_admin INTEGER NOT NULL DEFAULT 0,
    bound_at TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    last_used_at TEXT NOT NULL
)
"""

# 定时清理、按群失效、后续子群路由都要按群号查。
BINDING_GROUP_INDEX = """
CREATE INDEX IF NOT EXISTS idx_binding_group ON user_group_binding(group_id)
"""

_BINDING_COLUMNS = (
    "user_id, group_id, group_name, game_type, is_admin, "
    "bound_at, checked_at, last_used_at"
)


def get_db_path() -> Path:
    """全局库路径；单测可通过 patch 本函数指向临时目录。"""
    return GLOBAL_DB_PATH


def now_str() -> str:
    return datetime.now().isoformat(timespec="milliseconds")


def _connect() -> sqlite3.Connection:
    path = get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute(BINDING_TABLE)
    conn.execute(BINDING_GROUP_INDEX)
    return conn


def _row_to_dict(row) -> dict | None:
    if row is None:
        return None
    keys = [c.strip() for c in _BINDING_COLUMNS.split(",")]
    data = dict(zip(keys, row))
    data["is_admin"] = bool(data["is_admin"])
    return data


def _get_binding_core(user_id: int) -> dict | None:
    conn = _connect()
    try:
        row = conn.execute(
            f"SELECT {_BINDING_COLUMNS} FROM user_group_binding WHERE user_id=?",
            (int(user_id),),
        ).fetchone()
    finally:
        conn.close()
    return _row_to_dict(row)


def _upsert_binding_core(
    user_id: int,
    group_id: int,
    group_name: str,
    game_type: str,
    is_admin: bool,
    bound_at: str,
) -> dict:
    now = bound_at
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO user_group_binding "
            "(user_id, group_id, group_name, game_type, is_admin, "
            " bound_at, checked_at, last_used_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET "
            " group_id=excluded.group_id, group_name=excluded.group_name, "
            " game_type=excluded.game_type, is_admin=excluded.is_admin, "
            " bound_at=excluded.bound_at, checked_at=excluded.checked_at, "
            " last_used_at=excluded.last_used_at",
            (
                int(user_id),
                int(group_id),
                group_name,
                game_type,
                1 if is_admin else 0,
                now,
                now,
                now,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return {
        "user_id": int(user_id),
        "group_id": int(group_id),
        "group_name": group_name,
        "game_type": game_type,
        "is_admin": bool(is_admin),
        "bound_at": now,
        "checked_at": now,
        "last_used_at": now,
    }


def _update_role_core(user_id: int, is_admin: bool, checked_at: str) -> None:
    conn = _connect()
    try:
        conn.execute(
            "UPDATE user_group_binding SET is_admin=?, checked_at=? "
            "WHERE user_id=?",
            (1 if is_admin else 0, checked_at, int(user_id)),
        )
        conn.commit()
    finally:
        conn.close()


def _touch_core(user_id: int, last_used_at: str) -> None:
    conn = _connect()
    try:
        conn.execute(
            "UPDATE user_group_binding SET last_used_at=? WHERE user_id=?",
            (last_used_at, int(user_id)),
        )
        conn.commit()
    finally:
        conn.close()


def _delete_binding_core(user_id: int) -> int:
    conn = _connect()
    try:
        cur = conn.execute(
            "DELETE FROM user_group_binding WHERE user_id=?", (int(user_id),)
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def _drop_group_core(group_id: int) -> int:
    conn = _connect()
    try:
        cur = conn.execute(
            "DELETE FROM user_group_binding WHERE group_id=?", (int(group_id),)
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def _delete_inactive_core(cutoff: str) -> list[int]:
    """删除 last_used_at 早于 cutoff 的群卡，返回被删 user_id 供缓存失效。"""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT user_id FROM user_group_binding WHERE last_used_at < ?",
            (cutoff,),
        ).fetchall()
        user_ids = [int(row[0]) for row in rows]
        if user_ids:
            conn.executemany(
                "DELETE FROM user_group_binding WHERE user_id=?",
                [(user_id,) for user_id in user_ids],
            )
            conn.commit()
        return user_ids
    finally:
        conn.close()


# ---- 异步包装：sqlite 是阻塞 IO，统一丢线程池 ----


async def get_binding(user_id: int) -> dict | None:
    return await asyncio.to_thread(_get_binding_core, user_id)


async def upsert_binding(
    user_id: int,
    group_id: int,
    group_name: str,
    game_type: str,
    is_admin: bool,
    bound_at: str | None = None,
) -> dict:
    return await asyncio.to_thread(
        _upsert_binding_core,
        user_id,
        group_id,
        group_name,
        game_type,
        is_admin,
        bound_at or now_str(),
    )


async def update_role(user_id: int, is_admin: bool) -> None:
    await asyncio.to_thread(_update_role_core, user_id, is_admin, now_str())


async def touch_binding(user_id: int, last_used_at: str | None = None) -> None:
    await asyncio.to_thread(_touch_core, user_id, last_used_at or now_str())


async def delete_binding(user_id: int) -> int:
    return await asyncio.to_thread(_delete_binding_core, user_id)


async def drop_group_bindings(group_id: int) -> int:
    """群重建/删库后清掉指向它的群卡，避免用户落在不存在的库上。"""
    return await asyncio.to_thread(_drop_group_core, group_id)


async def delete_inactive_bindings(cutoff: str) -> list[int]:
    """删除长期未使用的私聊群卡，返回被删除的 QQ 列表。"""
    return await asyncio.to_thread(_delete_inactive_core, cutoff)
