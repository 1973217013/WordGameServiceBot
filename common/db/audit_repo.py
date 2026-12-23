"""审计日志清理与后续查询的数据层。

清理任务运行在请求上下文之外，不能走 ``group_connection``：它在提交后会
尝试写一条新的审计行。这里使用独立短连接按批次删除并逐批提交，避免一次
长事务长时间锁住群库。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from common.db.manager import GROUPS_DIR, get_db_path


def _audit_table_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_log'"
    ).fetchone()
    return row is not None


def delete_expired_audit(
    group_id: int,
    cutoff: str,
    batch_size: int = 1000,
) -> int:
    """删除单个群库中 created_at 早于 cutoff 的审计行，返回删除条数。"""
    conn = sqlite3.connect(get_db_path(group_id))
    conn.execute("PRAGMA busy_timeout=5000")
    total = 0
    try:
        if not _audit_table_exists(conn):
            return 0

        while True:
            cur = conn.execute(
                """
                DELETE FROM audit_log
                WHERE rowid IN (
                    SELECT rowid FROM audit_log
                    WHERE created_at < ?
                    LIMIT ?
                )
                """,
                (cutoff, batch_size),
            )
            conn.commit()
            deleted = cur.rowcount
            total += deleted
            if deleted < batch_size:
                break
    finally:
        conn.close()
    return total


def cleanup_all_group_audits(
    cutoff: str,
    batch_size: int = 1000,
    groups_dir: Path | None = None,
) -> tuple[int, list[tuple[int, str]]]:
    """遍历所有群库清理过期审计；单库失败不影响其它库。

    返回 ``(删除总数, [(group_id, error), ...])``。
    """
    root = groups_dir or GROUPS_DIR
    total = 0
    errors: list[tuple[int, str]] = []

    for db_path in sorted(root.glob("*.db")):
        if not db_path.stem.isdigit():
            continue
        group_id = int(db_path.stem)
        try:
            total += delete_expired_audit(group_id, cutoff, batch_size)
        except Exception as exc:  # noqa: BLE001 - 定时任务需继续处理其它群
            errors.append((group_id, str(exc)))

    return total, errors
