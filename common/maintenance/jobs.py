"""每日维护任务编排。

各项清理相互隔离，单项失败不阻断后续：

1. 过期审计与长期未使用私聊卡；
2. 等待导出队列空闲后清理导出残留；
3. 清理无主 SQLite 辅助文件；
4. 为旧群库补初始活跃记录；
5. 执行群不活跃警告、删库与退群。
"""

from __future__ import annotations

import asyncio
from datetime import datetime

from nonebot import get_bots, logger

from common.binding import cleanup_inactive
from common.db import activity_repo
from common.db.audit_repo import cleanup_all_group_audits
from common.db.manager import GROUPS_DIR
from common.export.cleanup import cleanup_export_residue
from common.export.manager import export_manager
from common.maintenance.files import cleanup_orphan_sidecars
from common.maintenance.lifecycle import scan_and_apply
from common.maintenance.settings import get_maintenance_settings
from common.maintenance.time_window import audit_cutoff


def _online_bot():
    try:
        bots = get_bots()
    except Exception:  # noqa: BLE001 - 脱离 NoneBot 的离线测试
        return None
    return next(iter(bots.values()), None)


def _known_db_group_ids() -> list[int]:
    if not GROUPS_DIR.exists():
        return []
    return [
        int(path.stem)
        for path in GROUPS_DIR.glob("*.db")
        if path.stem.isdigit()
    ]


async def run_daily_cleanup(
    now: datetime | None = None,
    bot=None,
) -> dict[str, int]:
    """执行每日清理，返回各类处理数量。"""
    current = now or datetime.now()
    settings = get_maintenance_settings()
    active_bot = bot if bot is not None else _online_bot()

    audit_cutoff_text = audit_cutoff(current, settings.audit_retention_days)
    audit_deleted, audit_errors = await asyncio.to_thread(
        cleanup_all_group_audits, audit_cutoff_text
    )

    binding_deleted = await cleanup_inactive(
        settings.binding_inactive_days, current
    )

    export_cleaned = 0
    export_idle = await export_manager.wait_idle(
        settings.export_wait_timeout_seconds
    )
    if export_idle:
        export_cleaned = await asyncio.to_thread(
            cleanup_export_residue,
            settings.export_retention_hours,
        )
    else:
        logger.warning("导出队列等待超时，跳过当天导出残留清理")

    sidecars_cleaned = 0
    if settings.cleanup_orphan_sidecars:
        sidecars_cleaned = await asyncio.to_thread(cleanup_orphan_sidecars)

    # 首次上线时没有历史活跃时间；给现存库补当前时间，避免误删老群。
    await activity_repo.backfill_known_groups(_known_db_group_ids(), current.isoformat(timespec="milliseconds"))

    lifecycle_counts = await scan_and_apply(active_bot, settings, current)

    logger.info(
        "每日维护完成：审计 {} 行，私聊卡 {} 张，导出残留 {} 项，"
        "无主辅助文件 {} 个，生命周期 {}",
        audit_deleted,
        binding_deleted,
        export_cleaned,
        sidecars_cleaned,
        lifecycle_counts,
    )
    for group_id, error in audit_errors:
        logger.warning("群 {} 审计清理失败：{}", group_id, error)

    return {
        "audit_deleted": audit_deleted,
        "binding_deleted": binding_deleted,
        "export_cleaned": export_cleaned,
        "sidecars_cleaned": sidecars_cleaned,
        "audit_errors": len(audit_errors),
        **lifecycle_counts,
    }
