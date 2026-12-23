"""卡片集合命令：新建 / 查看 / 删除集合、向集合添加 / 移除卡片。

集合是卡片的分组引用（关系同“物品集 - 物品”），本身不存正文：

- 所有成员可新建、查看；
- 添加 / 移除卡片、删除集合仅集合创建者本人与管理员；
- 删除集合需回复“确认”，只删除集合与引用关系，不删除卡片；
- 卡片需先用 ``/新建卡片`` 创建，添加时自动去重，不存在的卡片单独报错；
- 移除卡片只解除它与该集合的关系，不删除卡片正文。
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
    MAX_COLLECTION_NAME_LEN,
    NoteParseError,
    parse_collection_add,
    parse_name_batch,
    parse_optional_name,
)

create_collection_cmd = on_command("新建集合", priority=5, block=True)
view_collection_cmd = on_command("查看集合", priority=5, block=True)
delete_collection_cmd = on_command("删除集合", priority=5, block=True)
add_cards_cmd = on_command("添加卡片", priority=5, block=True)
remove_card_cmd = on_command("移除卡片", priority=5, block=True)

# group_id -> {"user_id": int, "names": list[str]}
pending_collection_delete: dict[int, dict] = {}
delete_confirm_watcher = on_message(priority=4, block=False)


@create_collection_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    try:
        name = parse_optional_name(
            args.extract_plain_text(), "集合名", MAX_COLLECTION_NAME_LEN
        )
    except NoteParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return
    if name is None:
        await safe_send(bot, event, "❌ 格式：/新建集合 集合名（一次新建一个）")
        return

    await ensure_group_schema(data_group_id(event))
    try:
        await note_repo.create_collection(
            data_group_id(event), name, owner_hash_of(event.user_id)
        )
    except note_repo.NoteError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await safe_send(
        bot, event,
        f"✅ 已新建集合“{name}”。\n"
        f"用 /添加卡片 {name}>>卡片名 加入卡片，用 /查看集合 {name} 查看。",
    )


@view_collection_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    try:
        name = parse_optional_name(
            args.extract_plain_text(), "集合名", MAX_COLLECTION_NAME_LEN
        )
    except NoteParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await ensure_group_schema(data_group_id(event))
    try:
        if name is None:
            collections = await note_repo.list_collections(data_group_id(event))
            if not collections:
                await safe_send(bot, event, "当前群还没有集合，用 /新建集合 创建")
                return
            lines = [
                f"· {c['name']}（{c['card_count']} 张）" for c in collections
            ]
            await safe_send(
                bot, event, f"📚 集合列表（{len(collections)}）：\n" + "\n".join(lines)
            )
            return

        detail = await note_repo.get_collection_detail(data_group_id(event), name)
    except note_repo.NoteError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    cards = detail["cards"]
    body = "、".join(cards) if cards else f"（空，用 /添加卡片 {name}>>卡片名 加入）"
    await safe_send(bot, event, f"📚 {detail['name']}（{len(cards)}）\n{body}")


@add_cards_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    try:
        collection_name, card_names = parse_collection_add(
            args.extract_plain_text()
        )
    except NoteParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    is_mgr = is_manager(await get_role(bot, event))
    await ensure_group_schema(data_group_id(event))
    try:
        result = await note_repo.add_cards(
            data_group_id(event),
            collection_name,
            card_names,
            owner_hash_of(event.user_id),
            is_mgr,
        )
    except note_repo.NoteError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    lines = []
    if result["added"]:
        lines.append("✅ 已加入：" + "、".join(result["added"]))
    if result["existed"]:
        lines.append("ℹ️ 已在集合中（自动去重）：" + "、".join(result["existed"]))
    for card_name, err in result["failed"]:
        lines.append(f"❌ “{card_name}”：{err}")
    await safe_send(bot, event, "\n".join(lines) or "没有变化")


@remove_card_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    # 语法与添加一致：集名>>卡片1<<卡片2，仅解除集合引用。
    try:
        collection_name, card_names = parse_collection_add(
            args.extract_plain_text()
        )
    except NoteParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    is_mgr = is_manager(await get_role(bot, event))
    await ensure_group_schema(data_group_id(event))
    try:
        result = await note_repo.remove_cards(
            data_group_id(event),
            collection_name,
            card_names,
            owner_hash_of(event.user_id),
            is_mgr,
        )
    except note_repo.NoteError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    lines = []
    if result["removed"]:
        lines.append("✅ 已从集合移除：" + "、".join(result["removed"]))
        lines.append("ℹ️ 仅解除集合关系，卡片正文未删除，可用 /查看卡片 查看。")
    for card_name, err in result["missing"]:
        lines.append(f"ℹ️ “{card_name}”{err}")
    await safe_send(bot, event, "\n".join(lines) or "没有变化")


@delete_collection_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    try:
        names = parse_name_batch(
            args.extract_plain_text(), "集合名", MAX_COLLECTION_NAME_LEN
        )
    except NoteParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    is_mgr = is_manager(await get_role(bot, event))
    await ensure_group_schema(data_group_id(event))
    try:
        plan = await note_repo.plan_delete_collections(
            data_group_id(event), names, owner_hash_of(event.user_id), is_mgr
        )
    except note_repo.NoteError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    pending_collection_delete[data_group_id(event)] = {
        "user_id": event.user_id,
        "names": names,
    }
    desc = "、".join(f"{p['name']}（{p['card_count']} 张）" for p in plan)
    await safe_send(
        bot, event,
        f"⚠️ 确认删除集合：{desc}？\n仅删除集合与卡片的引用关系，集合内卡片不会被删除。\n"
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
    pending = pending_collection_delete.get(gid) if gid is not None else None
    if not pending:
        return
    if pending["user_id"] != event.user_id:
        await safe_send(bot, event, "❌ 仅发起删除的本人可确认或取消")
        return

    pending_collection_delete.pop(gid, None)
    if text == "取消":
        await safe_send(bot, event, "已取消删除，集合未改动")
        return

    is_mgr = is_manager(await get_role(bot, event))
    try:
        result = await note_repo.delete_collections(
            data_group_id(event),
            pending["names"],
            owner_hash_of(event.user_id),
            is_mgr,
        )
    except note_repo.NoteError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await safe_send(
        bot, event, "🗑️ 已删除集合：" + "、".join(result["deleted"]) + "（卡片均保留）"
    )
