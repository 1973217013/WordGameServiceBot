"""数据导出限频与群信息读取（``game`` 表）。

限频口径：每群每个自然日最多成功导出一次；时间存库而非内存，重启不丢。
超级管理员的调试导出走旁路，不读取也不回写本字段，避免占用该群当天配额。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime

from .manager import group_connection


@dataclass(frozen=True)
class ExportState:
    group_id: int
    group_name: str
    game_type: str
    last_export_at: str | None


def _get_export_state_core(group_id: int) -> ExportState:
    with group_connection(group_id) as conn:
        row = conn.execute(
            "SELECT group_name, game_type, last_export_at "
            "FROM game WHERE group_id=?",
            (group_id,),
        ).fetchone()
    if not row:
        raise ValueError(f"group {group_id} 缺少 game 记录")
    return ExportState(
        group_id=group_id,
        group_name=row[0],
        game_type=row[1],
        last_export_at=row[2],
    )


def _mark_exported_core(group_id: int, when: str | None = None) -> None:
    stamp = when or datetime.now().isoformat(timespec="milliseconds")
    with group_connection(group_id) as conn:
        conn.execute(
            "UPDATE game SET last_export_at=? WHERE group_id=?",
            (stamp, group_id),
        )


async def get_export_state(group_id: int) -> ExportState:
    return await asyncio.to_thread(_get_export_state_core, group_id)


async def mark_exported(group_id: int, when: str | None = None) -> None:
    await asyncio.to_thread(_mark_exported_core, group_id, when)


def exported_on_date(last_export_at: str | None, date_text: str | None = None) -> bool:
    """最近导出时间是否落在指定自然日（默认今天，本地时区）。

    库存为定长 ISO 文本，直接按日期前缀比较；无法解析的旧值按“未导出”处理，
    避免脏数据把群永久锁死。
    """
    if not last_export_at or len(last_export_at) < 10:
        return False
    target = date_text or datetime.now().date().isoformat()
    return last_export_at[:10] == target
