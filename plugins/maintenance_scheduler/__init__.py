"""APScheduler 定时维护任务。

进程内调度随 NoneBot 启动；Linux 上的进程保活/开机重启交给 systemd。
任务每天在 ``config/maintenance.json`` 的 ``cleanup_time`` 执行一次，
``max_instances=1`` 防止上一天清理未结束时重叠执行。
"""

from __future__ import annotations

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from nonebot import get_driver, logger

from common.maintenance.jobs import run_daily_cleanup
from common.maintenance.settings import get_maintenance_settings
from common.maintenance.time_window import parse_hhmm

driver = get_driver()
_scheduler: AsyncIOScheduler | None = None


@driver.on_startup
async def start_maintenance_scheduler() -> None:
    global _scheduler

    settings = get_maintenance_settings()
    if not settings.enabled:
        logger.info("维护任务已在配置中禁用，不启动定时调度器")
        return

    try:
        cleanup_time = parse_hhmm(settings.cleanup_time)
    except ValueError:
        logger.exception("cleanup_time 配置非法，维护定时任务未启动")
        return

    scheduler = AsyncIOScheduler(timezone=settings.timezone)
    scheduler.add_job(
        run_daily_cleanup,
        trigger=CronTrigger(hour=cleanup_time.hour, minute=cleanup_time.minute),
        id="daily_maintenance_cleanup",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.start()
    _scheduler = scheduler
    logger.success(
        "维护定时任务已启动：每天 {}（{}）执行",
        settings.cleanup_time,
        settings.timezone,
    )


@driver.on_shutdown
async def stop_maintenance_scheduler() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
