"""自由卡片命令：新建 / 查看 / 修改 / 删除。

卡片是“首行卡名 + 多行正文”的无结构文本块，群内卡名唯一：

- 所有成员可新建、查看；
- 修改、删除仅创建者本人与管理员；修改为整体覆盖正文，卡名与集合引用不变；
- 删除支持批量并需回复“确认”，会自动解除它在所有集合中的引用（数据层处理）。

集合（卡片分组）命令见 ``collection_manager``。
"""

from nonebot import on_command, on_message
from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent
from nonebot.params import CommandArg

from common import safe_send
from common.db import note_repo
from common.db.manager import ensure_group_schema
from common.permission import get_role, is_manager
from common.scope import current_group_id, data_group_id
from plugins.robot_middleware.group_user_resolver import owner_hash_of
from plugins.robot_middleware.note_parser import (
    MAX_CARD_NAME_LEN,
    NoteParseError,
    parse_card_create,
    parse_name_batch,
    parse_optional_name,
)

create_card_cmd = on_command("新建卡片", priority=5, block=True)
view_card_cmd = on_command("查看卡片", priority=5, block=True)
update_card_cmd = on_command("修改卡片", priority=5, block=True)
delete_card_cmd = on_command("删除卡片", priority=5, block=True)

# group_id -> {"user_id": int, "names": list[str]}
pending_card_delete: dict[int, dict] = {}
delete_confirm_watcher = on_message(priority=4, block=False)


@create_card_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    try:
        name, content = parse_card_create(args.extract_plain_text())
    except NoteParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await ensure_group_schema(data_group_id(event))
    try:
        await note_repo.create_card(
            data_group_id(event), name, content, owner_hash_of(event.user_id)
        )
    except note_repo.NoteError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await safe_send(
        bot, event, f"✅ 已新建卡片“{name}”，可用 /查看卡片 {name} 查看"
    )


@view_card_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    try:
        name = parse_optional_name(
            args.extract_plain_text(), "卡片名", MAX_CARD_NAME_LEN,
            forbid_whitespace=True,
        )
    except NoteParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await ensure_group_schema(data_group_id(event))
    try:
        if name is None:
            names = await note_repo.list_cards(data_group_id(event))
            if not names:
                await safe_send(bot, event, "当前群还没有卡片，用 /新建卡片 创建")
                return
            await safe_send(
                bot, event,
                f"🗂 卡片列表（{len(names)}）：\n" + "\n".join(f"· {n}" for n in names),
            )
            return

        card = await note_repo.get_card(data_group_id(event), name)
    except note_repo.NoteError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await safe_send(bot, event, f"🗂 {card['name']}\n\n{card['content']}")


@update_card_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    # 与新建同构：首行卡名 + 换行完整新正文，整体覆盖。
    try:
        name, content = parse_card_create(args.extract_plain_text())
    except NoteParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    is_mgr = is_manager(await get_role(bot, event))
    await ensure_group_schema(data_group_id(event))
    try:
        await note_repo.update_card(
            data_group_id(event),
            name,
            content,
            owner_hash_of(event.user_id),
            is_mgr,
        )
    except note_repo.NoteError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await safe_send(
        bot, event,
        f"✅ 已更新卡片“{name}”的内容，卡名与各集合引用不变；"
        f"用 /查看卡片 {name} 查看",
    )


@delete_card_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    try:
        names = parse_name_batch(
            args.extract_plain_text(), "卡片名", MAX_CARD_NAME_LEN,
            forbid_whitespace=True,
        )
    except NoteParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    is_mgr = is_manager(await get_role(bot, event))
    await ensure_group_schema(data_group_id(event))
    try:
        plan = await note_repo.plan_delete_cards(
            data_group_id(event), names, owner_hash_of(event.user_id), is_mgr
        )
    except note_repo.NoteError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    pending_card_delete[data_group_id(event)] = {
        "user_id": event.user_id,
        "names": names,
    }
    desc = "、".join(p["name"] for p in plan)
    await safe_send(
        bot, event,
        f"⚠️ 确认删除卡片：{desc}？\n卡片正文及其在所有集合中的引用将被移除且不可恢复。\n"
        "请回复“确认”执行，回复“取消”放弃。",
    )


@delete_confirm_watcher.handle()
async def _(bot: Bot, event: MessageEvent):
    if not isinstance(event, MessageEvent):
        return
    text = event.get_plaintext().strip()
    if text not in ("确认", "取消"):
        return

    gid = current_group_id(event)
    pending = pending_card_delete.get(gid) if gid is not None else None
    if not pending:
        return
    if pending["user_id"] != event.user_id:
        await safe_send(bot, event, "❌ 仅发起删除的本人可确认或取消")
        return

    pending_card_delete.pop(gid, None)
    if text == "取消":
        await safe_send(bot, event, "已取消删除，卡片未改动")
        return

    is_mgr = is_manager(await get_role(bot, event))
    try:
        result = await note_repo.delete_cards(
            data_group_id(event),
            pending["names"],
            owner_hash_of(event.user_id),
            is_mgr,
        )
    except note_repo.NoteError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await safe_send(
        bot, event, "🗑️ 已删除卡片：" + "、".join(result["deleted"])
    )
