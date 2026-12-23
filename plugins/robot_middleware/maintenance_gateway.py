"""维护时段全局网关，同时记录群最后响应命令时间。

必须先于私聊解析和初始化守卫执行：维护窗内普通用户命令直接静默，避免触发
角色刷新、私聊卡 touch 或业务写库。放行的命令/二段确认才刷新活跃时间。
"""

from __future__ import annotations

from nonebot.adapters import Bot, Event
from nonebot.adapters.onebot.v11 import GroupMessageEvent, PrivateMessageEvent
from nonebot.exception import IgnoredException
from nonebot.message import run_preprocessor
from nonebot.params import Command

from common import activity, binding, safe_send
from common.group_relation import get_parent_id
from common.maintenance.guard import evaluate_request, first_line
from common.maintenance.settings import get_maintenance_settings
from common.maintenance.time_window import is_maintenance_active
from common.permission import is_superuser


async def _activity_group_id(event: Event) -> int | None:
    """父子群按父数据域记录活跃；私聊无群卡时无法归属，跳过。"""
    if isinstance(event, GroupMessageEvent):
        parent_id = await get_parent_id(event.group_id)
        return parent_id or event.group_id

    if isinstance(event, PrivateMessageEvent):
        card = await binding.get_card(event.user_id)
        if card is None:
            return None
        parent_id = await get_parent_id(card.group_id)
        return parent_id or card.group_id

    return None


async def _touch_activity_if_needed(
    event: Event,
    command_name: str | None,
    text: str,
) -> None:
    settings = get_maintenance_settings()
    is_confirm = first_line(text) in set(settings.confirm_words)
    if command_name is None and not is_confirm:
        return

    group_id = await _activity_group_id(event)
    await activity.touch(
        group_id,
        throttle_seconds=settings.activity_throttle_seconds,
    )


@run_preprocessor
async def maintenance_gateway(
    bot: Bot,
    event: Event,
    cmd: tuple[str, ...] | None = Command(),
) -> None:
    settings = get_maintenance_settings()
    text = event.get_plaintext()
    command_name = cmd[0] if cmd else None

    active = is_maintenance_active(
        None,
        settings.enabled,
        settings.start,
        settings.end,
    )

    if not active:
        await _touch_activity_if_needed(event, command_name, text)
        return

    decision = evaluate_request(
        maintenance_active=True,
        is_superuser=is_superuser(event.user_id),
        command_name=command_name,
        text=text,
        readonly_commands=settings.readonly_commands,
        confirm_words=settings.confirm_words,
        blocked_message=settings.blocked_message(),
    )

    if decision.allowed:
        await _touch_activity_if_needed(event, command_name, text)
        return

    if decision.silent:
        raise IgnoredException("maintenance window: silent for non-superuser")

    await safe_send(bot, event, decision.message or settings.blocked_message())
    raise IgnoredException("maintenance window: write command blocked")
