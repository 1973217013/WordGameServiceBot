"""群不活跃警告、自动删库退群与父子群整体生命周期。

父子群共用一个数据域，活跃记录和到期动作都以父群（数据群）为单位；到期时
父群与全部子群一起退群。未初始化群没有业务库，因此不发数据清理警告，只在
配置允许且达到退群天数后退群。

调用 OneBot 失败时不删本地库，等下一轮重试；“机器人已不在群”类错误视为
退群成功，避免群已解散/被踢后永久阻塞本地清理。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from nonebot import logger

from common import activity
from common.binding import forget_group
from common.db import activity_repo
from common.db.manager import delete_group_db, is_initialized
from common.group_relation import clear_cache, delete_family_relations, list_children
from common.maintenance.settings import MaintenanceSettings

NOT_IN_GROUP_HINTS = (
    "not in group",
    "group not found",
    "不在该群",
    "不是该群成员",
    "已退出该群",
    "群不存在",
    "群已解散",
)


@dataclass(frozen=True)
class LifecycleDecision:
    group_id: int
    action: str  # warn / delete / leave
    targets: tuple[int, ...] = field(default_factory=tuple)
    reason: str = ""


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def classify_activity(
    row: dict,
    *,
    initialized: bool,
    child_ids: list[int] | tuple[int, ...],
    now: datetime,
    settings: MaintenanceSettings,
) -> LifecycleDecision | None:
    group_id = int(row["group_id"])
    if group_id in settings.protected_groups:
        return None

    last_active = parse_time(row.get("last_command_at"))
    if last_active is None:
        return None

    inactive_days = (now - last_active).days
    targets = tuple([group_id, *child_ids])

    if initialized:
        if inactive_days >= settings.group_delete_days:
            return LifecycleDecision(
                group_id=group_id,
                action="delete",
                targets=targets,
                reason=f"inactive {inactive_days} days",
            )

        warned_at = parse_time(row.get("inactive_warned_at"))
        if (
            inactive_days >= settings.group_warn_days
            and warned_at is None
        ):
            return LifecycleDecision(
                group_id=group_id,
                action="warn",
                targets=targets,
                reason=f"inactive {inactive_days} days",
            )
        return None

    if (
        settings.auto_leave_uninitialized
        and inactive_days >= settings.group_delete_days
    ):
        return LifecycleDecision(
            group_id=group_id,
            action="leave",
            targets=(group_id,),
            reason=f"uninitialized and inactive {inactive_days} days",
        )

    return None


async def send_group_message(bot, group_id: int, text: str) -> bool:
    try:
        await bot.send_group_msg(group_id=int(group_id), message=text)
        return True
    except Exception as exc:  # noqa: BLE001 - 单个群发送失败不影响其它群
        logger.warning("生命周期警告发送失败 group={}：{}", group_id, exc)
        return False


async def leave_group(bot, group_id: int) -> bool:
    try:
        await bot.call_api("set_group_leave", group_id=int(group_id))
        return True
    except Exception as exc:  # noqa: BLE001
        message = str(exc).lower()
        if any(hint in message for hint in NOT_IN_GROUP_HINTS):
            return True
        logger.warning("退群失败 group={}：{}", group_id, exc)
        return False


async def _cleanup_local_family(group_id: int, targets: tuple[int, ...]) -> None:
    await delete_group_db(group_id)
    await delete_family_relations(group_id)
    for target_id in targets:
        await forget_group(target_id)
    await activity_repo.delete_activity(group_id)
    clear_cache()
    activity.clear_cache()


async def execute_decision(bot, decision: LifecycleDecision, text: str) -> bool:
    if decision.action == "warn":
        success = False
        for target_id in decision.targets:
            if await send_group_message(bot, target_id, text):
                success = True
        if success:
            await activity_repo.mark_warned(decision.group_id)
        return success

    # delete / leave：所有目标群都确认退出（或本就不在群）后再清理本地数据。
    for target_id in decision.targets:
        if not await leave_group(bot, target_id):
            logger.warning(
                "生命周期清理中止，等待下轮重试 group={} target={}",
                decision.group_id,
                target_id,
            )
            return False

    if decision.action == "delete":
        await _cleanup_local_family(decision.group_id, decision.targets)
        logger.success(
            "已清理长期不活跃群数据并退群 group={} targets={}",
            decision.group_id,
            decision.targets,
        )
    else:
        await activity_repo.delete_activity(decision.group_id)
        await forget_group(decision.group_id)
        logger.info("未初始化群长期无命令，已退群 group={}", decision.group_id)

    return True


async def scan_and_apply(
    bot,
    settings: MaintenanceSettings,
    now: datetime | None = None,
) -> dict[str, int]:
    """扫描全部活跃记录并执行到期动作；无 Bot 连接时只返回计划数量。"""
    current = now or datetime.now()
    rows = await activity_repo.list_activity()

    counts = {"warned": 0, "deleted": 0, "left": 0, "skipped": 0}
    warning_text = settings.inactive_warning_message()

    for row in rows:
        group_id = int(row["group_id"])
        child_ids = await list_children(group_id)
        initialized = is_initialized(group_id)

        decision = classify_activity(
            row,
            initialized=initialized,
            child_ids=child_ids,
            now=current,
            settings=settings,
        )
        if decision is None:
            continue

        if bot is None:
            counts["skipped"] += 1
            logger.info("生命周期任务无在线 Bot，跳过执行：{}", decision)
            continue

        success = await execute_decision(bot, decision, warning_text)
        if not success:
            counts["skipped"] += 1
            continue

        if decision.action == "warn":
            counts["warned"] += 1
        elif decision.action == "delete":
            counts["deleted"] += 1
        else:
            counts["left"] += 1

    return counts
