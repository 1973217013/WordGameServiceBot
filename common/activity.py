"""群活跃时间节流写入。

23/30 天生命周期只需要天级精度，因此每条命令都更新全局库没有必要。进程内
按数据群节流，默认 10 分钟最多落盘一次；进程重启最多丢失一个节流窗口。
"""

from __future__ import annotations

from datetime import datetime

from nonebot import logger

from common.db import activity_repo

_last_write: dict[int, datetime] = {}


def clear_cache() -> None:
    """仅供单测使用。"""
    _last_write.clear()


def should_write(
    group_id: int,
    now: datetime,
    throttle_seconds: int,
    *,
    force: bool = False,
) -> bool:
    if force:
        return True
    last = _last_write.get(int(group_id))
    if last is None:
        return True
    return (now - last).total_seconds() >= throttle_seconds


async def touch(
    group_id: int | None,
    *,
    now: datetime | None = None,
    throttle_seconds: int = 600,
    force: bool = False,
) -> bool:
    if group_id is None:
        return False

    gid = int(group_id)
    current = now or datetime.now()
    if not should_write(gid, current, throttle_seconds, force=force):
        return False

    _last_write[gid] = current
    try:
        await activity_repo.touch_activity(gid, current.isoformat(timespec="milliseconds"))
        return True
    except Exception:  # noqa: BLE001 - 活跃时间失败不能影响命令本身
        logger.exception("群活跃时间写入失败 group={}", gid)
        return False
