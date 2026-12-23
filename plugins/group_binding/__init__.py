"""/切换群 与 /当前群：私聊绑定数据群的公共命令。

群卡是私聊命令的“数据域指针”，一人一张、重复绑定即覆盖：

- ``/切换群 <群号>``：校验群号存在、机器人可见、本人在群内，并取该群
  当前文游类型与管理身份，写入 ``data/global.db`` 并刷新内存缓存；
- ``/当前群``：查看卡片（群号 / 群名 / 模式 / 身份 / 绑定时间 / 上次使用）。

两条命令都用 ``rule=PRIVATE_ONLY`` 限定只走私聊：群里发出去不响应，
也不会抢占消息。业务逻辑写成独立函数，便于离线单测。
"""

from datetime import datetime

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Bot, Message, PrivateMessageEvent
from nonebot.params import CommandArg
from nonebot.rule import Rule

from common import binding, safe_send
from common.db.manager import get_game_type, is_initialized
from common.group_relation import get_parent_id
from common.group_roles import effective_group_role
from common.permission import is_superuser


def _is_private(event) -> bool:
    """两条命令只走私聊：群里发出去不响应，也不占用消息。"""
    return isinstance(event, PrivateMessageEvent)


PRIVATE_ONLY = Rule(_is_private)

switch_group_cmd = on_command(
    "切换群", rule=PRIVATE_ONLY, priority=5, block=True
)
current_group_cmd = on_command(
    "当前群", rule=PRIVATE_ONLY, priority=5, block=True
)

ROLE_LABELS = {"owner": "群主", "admin": "管理员", "member": "成员"}


def _fmt_time(value: str) -> str:
    try:
        return datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return value or "-"


def _render_card(card: binding.BindingCard, parent_id: int | None = None) -> str:
    role = "管理员" if card.is_admin else "成员"
    parent_line = f"\n数据父群：{parent_id}" if parent_id else ""
    return (
        "🪪 当前绑定群\n"
        f"群号：{card.group_id}\n"
        f"群名：{card.group_name or '（未知）'}\n"
        f"模式：{card.game_type}\n"
        f"身份：{role}"
        f"{parent_line}\n"
        f"绑定时间：{_fmt_time(card.bound_at)}\n"
        f"上次使用：{_fmt_time(card.last_used_at)}"
    )


async def switch_group(bot: Bot, event: PrivateMessageEvent, raw: str) -> None:
    tokens = raw.strip().split()
    if not tokens or not tokens[0].isdigit():
        await safe_send(bot, event, "❌ 用法：/切换群 <群号>")
        return

    group_id = int(tokens[0])
    parent_id = await get_parent_id(group_id)
    data_group_id = parent_id or group_id
    if not is_initialized(data_group_id):
        if parent_id:
            await safe_send(bot, event, f"❌ 父群（{parent_id}）尚未初始化")
        else:
            await safe_send(bot, event, f"❌ 群（{group_id}）尚未初始化")
        return

    try:
        group_info = await bot.get_group_info(group_id=group_id)
    except Exception:  # noqa: BLE001 - 群号错误或机器人不在群内
        await safe_send(
            bot,
            event,
            "❌ 无法读取群信息，请检查群号或机器人是否在群内",
        )
        return

    try:
        member = await bot.get_group_member_info(
            group_id=group_id, user_id=event.user_id, no_cache=True
        )
    except Exception:  # noqa: BLE001 - 不在群内
        await safe_send(bot, event, f"❌ 你不在群（{group_id}）内")
        return

    superuser = is_superuser(event.user_id)
    if superuser:
        role = "owner"
    else:
        role = await effective_group_role(
            bot,
            group_id,
            event.user_id,
            source_role=str(member.get("role") or ""),
        )
    if role not in ROLE_LABELS:
        role = "member"

    try:
        game_type = await get_game_type(data_group_id)
    except (ValueError, FileNotFoundError):
        await safe_send(bot, event, "❌ 群数据异常，请重新初始化")
        return

    card = await binding.bind(
        user_id=event.user_id,
        group_id=group_id,
        group_name=str(group_info.get("group_name") or ""),
        game_type=game_type,
        is_admin=superuser or role in ("owner", "admin"),
    )

    await safe_send(
        bot,
        event,
        "✅ 已切换数据群\n"
        f"群号：{card.group_id}\n"
        f"群名：{card.group_name or '（未知）'}\n"
        f"模式：{card.game_type}\n"
        f"身份：{ROLE_LABELS.get(role, role)}",
    )


async def show_current_group(bot: Bot, event: PrivateMessageEvent) -> None:
    card = await binding.get_card(event.user_id)
    if card is None:
        await safe_send(bot, event, "❌ 请先 /切换群 <群号>")
        return

    parent_id = await get_parent_id(card.group_id)
    data_group_id = parent_id or card.group_id
    if not is_initialized(data_group_id):
        await binding.forget(event.user_id)
        if parent_id:
            message = f"❌ 绑定群的父群（{parent_id}）尚未初始化，已解除绑定"
        else:
            message = (
                f"❌ 绑定的群（{card.group_id}）尚未初始化，已解除绑定"
            )
        await safe_send(bot, event, message)
        return

    await safe_send(bot, event, _render_card(card, parent_id))


@switch_group_cmd.handle()
async def _(bot: Bot, event: PrivateMessageEvent, args: Message = CommandArg()):
    await switch_group(bot, event, args.extract_plain_text())


@current_group_cmd.handle()
async def _(bot: Bot, event: PrivateMessageEvent):
    await show_current_group(bot, event)
