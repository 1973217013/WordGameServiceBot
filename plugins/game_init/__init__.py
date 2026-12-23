from nonebot import on_command, on_message
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, Message
from nonebot.params import CommandArg

from common import safe_send
from common.binding import forget_group
from common.config import get_supported_game_types
from common.permission import get_role
from common.db.manager import (
    delete_group_db,
    get_db_path,
    init_group,
    is_initialized,
)
from common.group_relation import get_parent_id

init_cmd = on_command("文游初始化", priority=5, block=True)
confirm_watcher = on_message(priority=4, block=False)

pending_confirm: dict[int, dict] = {}


@init_cmd.handle()
async def _(bot: Bot, event: GroupMessageEvent, args: Message = CommandArg()):
    if await get_role(bot, event) != "owner":
        await safe_send(bot, event, "❌ 仅群主可执行文游初始化")
        return

    parent_id = await get_parent_id(event.group_id)
    if parent_id is not None:
        await safe_send(
            bot,
            event,
            f"❌ 本群已绑定父群（{parent_id}），不能独立初始化；"
            "请先 /解绑父群",
        )
        return

    tokens = args.extract_plain_text().strip().split()
    if not tokens:
        await safe_send(bot, event, "❌ 请指定文游类型，例如 /文游初始化 rpg")
        return

    game_type = tokens[0].lower()
    supported = get_supported_game_types()
    if game_type not in supported:
        await safe_send(
            bot, event, f"❌ 不支持的文游类型，当前支持：{'、'.join(supported)}"
        )
        return

    overwrite = is_initialized(event.group_id)
    pending_confirm[event.group_id] = {
        "user_id": event.user_id,
        "game_type": game_type,
        "overwrite": overwrite,
    }
    warning = (
        "⚠️ 本群已初始化，确认后将清空并重建数据库，现有数据将全部丢失。\n"
        if overwrite
        else ""
    )
    await safe_send(
        bot,
        event,
        f"{warning}请回复“确认”执行初始化（类型：{game_type}），回复“取消”放弃。",
    )


@confirm_watcher.handle()
async def _(bot: Bot, event: GroupMessageEvent):
    text = event.get_plaintext().strip()
    if text not in ("确认", "取消"):
        return
    pending = pending_confirm.get(event.group_id)
    if not pending:
        return

    if pending["user_id"] != event.user_id:
        await safe_send(bot, event, "❌ 仅发起初始化的群主本人可确认或取消")
        return

    pending_confirm.pop(event.group_id, None)

    if text == "取消":
        await safe_send(bot, event, "已取消文游初始化，数据未改动")
        return

    if pending["overwrite"]:
        await delete_group_db(event.group_id)

    group_info = await bot.get_group_info(group_id=event.group_id)
    group_name = group_info.get("group_name", "")
    try:
        await init_group(event.group_id, group_name, pending["game_type"])
    except FileExistsError:
        await safe_send(bot, event, "❌ 数据库已存在，初始化中止")
        return

    # 重建会清空数据、且可能换掉文游类型：指向本群的私聊群卡一律失效，
    # 需要成员重新 /切换群，避免拿着旧模式/旧数据域继续操作。
    await forget_group(event.group_id)

    await safe_send(
        bot,
        event,
        f"✅ 文游初始化成功\n类型：{pending['game_type']}\n"
        f"数据库：{get_db_path(event.group_id).name}",
    )
