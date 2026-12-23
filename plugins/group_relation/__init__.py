"""/绑定父群 与 /解绑父群：子群共用父群数据库的关系命令。

第一版只支持一层父子关系。绑定/换绑会删除子群自己的业务库（需二次确认），
子群只保留全局库中的父指针；解绑只删关系，不删除父群数据。

权限：

- 绑定、换绑、解绑都只能由子群群主发起（超管旁路）；
- 绑定时还要求发起者是父群管理员/群主（超管旁路）；
- 绑定后的日常管理权限走“子群管理员 ∪ 父群管理员”，见
  :mod:`common.group_roles`。
"""

from nonebot import on_command, on_message
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, Message
from nonebot.params import CommandArg
from nonebot.rule import Rule

from common import safe_send
from common.binding import forget_group
from common.db.manager import delete_group_db, is_initialized
from common.group_relation import (
    bind_parent,
    count_children,
    get_parent_id,
    unbind_parent,
)
from common.group_roles import is_superuser, query_member_role

def _is_group(event) -> bool:
    return isinstance(event, GroupMessageEvent)


GROUP_ONLY = Rule(_is_group)

bind_parent_cmd = on_command(
    "绑定父群", rule=GROUP_ONLY, priority=5, block=True
)
unbind_parent_cmd = on_command(
    "解绑父群", rule=GROUP_ONLY, priority=5, block=True
)
confirm_watcher = on_message(priority=4, block=False)

# 每个子群同一时间只保留一个待确认的绑定/解绑操作。
pending_confirm: dict[int, dict] = {}


def _parse_group_id(raw: str) -> int | None:
    tokens = raw.strip().split()
    if not tokens or not tokens[0].isdigit():
        return None
    return int(tokens[0])


async def _check_child_owner(bot: Bot, event: GroupMessageEvent) -> bool:
    if is_superuser(event.user_id):
        return True
    try:
        role = await query_member_role(bot, event.group_id, event.user_id)
    except Exception:  # noqa: BLE001
        role = ""
    return role == "owner"


async def _validate_parent(
    bot: Bot,
    child_id: int,
    parent_id: int,
    user_id: int,
) -> str | None:
    """返回错误消息；None 表示父群与操作者身份均合法。"""
    if parent_id == child_id:
        return "❌ 不能绑定本群为父群"

    if await count_children(child_id) > 0:
        return "❌ 本群已是其它群的父群，不能再绑定父群"

    if not is_initialized(parent_id):
        return f"❌ 父群（{parent_id}）尚未初始化"

    grandparent_id = await get_parent_id(parent_id)
    if grandparent_id is not None:
        return "❌ 父群自身也绑定了其它父群，当前仅支持一层关系"

    try:
        await bot.get_group_info(group_id=parent_id)
    except Exception:  # noqa: BLE001 - 机器人不在父群或群号无效
        return "❌ 无法读取父群信息，请检查群号或机器人是否在父群内"

    if is_superuser(user_id):
        return None

    try:
        parent_role = await query_member_role(bot, parent_id, user_id)
    except Exception:  # noqa: BLE001 - 操作者不在父群
        return "❌ 你不在该父群内"

    if parent_role not in ("owner", "admin"):
        return "❌ 你必须是父群管理员才能绑定"
    return None


async def bind_parent_group(
    bot: Bot,
    event: GroupMessageEvent,
    raw: str,
) -> None:
    parent_id = _parse_group_id(raw)
    if parent_id is None:
        await safe_send(bot, event, "❌ 用法：/绑定父群 <父群号>")
        return

    if not await _check_child_owner(bot, event):
        await safe_send(bot, event, "❌ 仅子群群主可绑定父群")
        return

    error = await _validate_parent(
        bot, event.group_id, parent_id, event.user_id
    )
    if error:
        await safe_send(bot, event, error)
        return

    current_parent_id = await get_parent_id(event.group_id)
    local_db_exists = is_initialized(event.group_id)

    if current_parent_id == parent_id and not local_db_exists:
        await safe_send(bot, event, f"ℹ️ 本群已绑定父群（{parent_id}）")
        return

    warnings: list[str] = []
    if current_parent_id is not None and current_parent_id != parent_id:
        warnings.append(
            f"当前父群为 {current_parent_id}，换绑后将解除旧父子关系。"
        )
    if local_db_exists:
        warnings.append("本群已有独立数据库，绑定后会删除且无法恢复。")

    if warnings:
        pending_confirm[event.group_id] = {
            "action": "bind",
            "user_id": event.user_id,
            "parent_id": parent_id,
            "delete_local": local_db_exists,
        }
        await safe_send(
            bot,
            event,
            "⚠️ " + "\n".join(warnings)
            + f"\n确认绑定到 {parent_id} 请回复“确认”，回复“取消”放弃。",
        )
        return

    await _execute_bind(bot, event, parent_id, delete_local=False)


async def _execute_bind(
    bot: Bot,
    event: GroupMessageEvent,
    parent_id: int,
    *,
    delete_local: bool,
) -> None:
    if delete_local:
        await delete_group_db(event.group_id)

    await bind_parent(event.group_id, parent_id, event.user_id)
    await safe_send(
        bot,
        event,
        f"✅ 已绑定父群（{parent_id}）\n"
        "本群命令将直接读写父群数据，审计仍记录本子群来源。",
    )


async def unbind_parent_group(bot: Bot, event: GroupMessageEvent) -> None:
    if not await _check_child_owner(bot, event):
        await safe_send(bot, event, "❌ 仅子群群主可解绑父群")
        return

    parent_id = await get_parent_id(event.group_id)
    if parent_id is None:
        await safe_send(bot, event, "❌ 本群当前未绑定父群")
        return

    child_count = await count_children(event.group_id)
    if child_count > 0:
        await safe_send(
            bot,
            event,
            f"❌ 仍有 {child_count} 个子群绑定本群，请先解绑子群",
        )
        return

    pending_confirm[event.group_id] = {
        "action": "unbind",
        "user_id": event.user_id,
        "parent_id": parent_id,
    }
    await safe_send(
        bot,
        event,
        f"⚠️ 解绑后本群将无法继续读写父群（{parent_id}）数据，父群数据不受影响。\n"
        "回复“确认”解绑，回复“取消”放弃。",
    )


async def confirm_pending(
    bot: Bot,
    event: GroupMessageEvent,
    text: str,
) -> None:
    if text not in ("确认", "取消"):
        return

    pending = pending_confirm.get(event.group_id)
    if not pending:
        return

    if pending["user_id"] != event.user_id:
        await safe_send(bot, event, "❌ 仅发起操作的群主本人可确认或取消")
        return

    pending_confirm.pop(event.group_id, None)
    if text == "取消":
        await safe_send(bot, event, "已取消，关系未改动")
        return

    if pending["action"] == "bind":
        await _execute_bind(
            bot,
            event,
            pending["parent_id"],
            delete_local=pending.get("delete_local", False),
        )
        return

    parent_id = pending["parent_id"]
    await unbind_parent(event.group_id)
    # 子群数据域消失，清掉指向该子群的私聊群卡，避免继续落在无效路由上。
    await forget_group(event.group_id)
    await safe_send(bot, event, f"✅ 已解除与父群（{parent_id}）的绑定")


@bind_parent_cmd.handle()
async def _(bot: Bot, event: GroupMessageEvent, args: Message = CommandArg()):
    await bind_parent_group(bot, event, args.extract_plain_text())


@unbind_parent_cmd.handle()
async def _(bot: Bot, event: GroupMessageEvent):
    await unbind_parent_group(bot, event)


@confirm_watcher.handle()
async def _(bot: Bot, event: GroupMessageEvent):
    if not isinstance(event, GroupMessageEvent):
        return
    await confirm_pending(bot, event, event.get_plaintext().strip())
