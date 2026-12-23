"""物品集命令 + 随机抽取。

物品集是不含字段的纯名称集合（像文件夹）：

- 管理员：新建 / 删除物品集、增添 / 移除集合内物品；
- 所有成员：查看物品集、随机抽取。

语法：

- 新建：``/新建物品集 集名``（集名不可重名）
- 查看：``/查看物品集 [集名]``
- 删除：``/删除物品集 集名1<<集名2``
- 增添：``/增添物品 集名>>物品1<<物品2``（只能加入已存在物品，自动去重）
- 移除：``/移除物品集物品 集名>>物品1<<物品2``
- 抽取：``/抽取物品 集名,数量,是否重复``（默认 1 个、不重复；
  不重复且数量超过池大小时截断为全部，可重复时有放回），结果只展示不发放；
- 抽取奖励：``/抽取奖励 集名,数量,是否重复``，抽取结果直接放入背包；
  管理员可在消息中 @ 他人代抽，普通成员只能抽给自己。
"""

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent
from nonebot.params import CommandArg

from common import safe_send
from common.db.bag_repo import add_entries
from common.db.item_set_repo import (
    ItemSetError,
    add_items,
    create_set,
    delete_sets,
    draw_items,
    get_set_detail,
    list_sets,
    remove_items,
)
from common.db.manager import ensure_group_schema
from common.permission import get_role, is_manager
from common.scope import data_group_id
from plugins.robot_middleware.group_user_resolver import (
    extract_at_and_text,
    owner_hash_of,
)
from plugins.robot_middleware.item_set_parser import (
    ItemSetParseError,
    parse_draw_args,
    parse_set_items,
)

create_set_cmd = on_command("新建物品集", priority=5, block=True)
view_set_cmd = on_command("查看物品集", priority=5, block=True)
delete_set_cmd = on_command("删除物品集", priority=5, block=True)
add_item_cmd = on_command("增添物品", priority=5, block=True)
remove_item_cmd = on_command("移除物品集物品", priority=5, block=True)
draw_cmd = on_command("抽取物品", priority=5, block=True)
draw_reward_cmd = on_command("抽取奖励", priority=5, block=True)


@create_set_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    if not is_manager(await get_role(bot, event)):
        await safe_send(bot, event, "❌ 仅群主或管理员可新建物品集")
        return

    name = args.extract_plain_text().strip().splitlines()[0].strip() if args else ""
    if not name or "<<" in name:
        await safe_send(bot, event, "❌ 格式：/新建物品集 集名（一次新建一个）")
        return

    await ensure_group_schema(data_group_id(event))
    try:
        await create_set(data_group_id(event), name)
    except ItemSetError as e:
        await safe_send(bot, event, f"❌ {e}")
        return
    await safe_send(bot, event, f"✅ 已新建物品集“{name}”")


@view_set_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    raw = args.extract_plain_text().strip()
    name = raw.splitlines()[0].strip() if raw else ""

    try:
        if not name:
            names = await list_sets(data_group_id(event))
            if not names:
                await safe_send(bot, event, "当前群还没有物品集")
                return
            await safe_send(
                bot, event,
                "📁 物品集列表：\n" + "\n".join(f"· {n}" for n in names),
            )
            return

        set_name, items = await get_set_detail(data_group_id(event), name)
        body = "、".join(items) if items else "（空，用 /增添物品 加入）"
        await safe_send(bot, event, f"📁 {set_name}（{len(items)}）\n{body}")
    except ItemSetError as e:
        await safe_send(bot, event, f"❌ {e}")


@delete_set_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    if not is_manager(await get_role(bot, event)):
        await safe_send(bot, event, "❌ 仅群主或管理员可删除物品集")
        return

    names = [n.strip() for n in args.extract_plain_text().split("<<") if n.strip()]
    if not names:
        await safe_send(bot, event, "❌ 请填写要删除的物品集名，多个可用 << 分隔")
        return

    await ensure_group_schema(data_group_id(event))
    result = await delete_sets(data_group_id(event), names)

    lines = []
    if result["deleted"]:
        lines.append("✅ 已删除物品集：" + "、".join(result["deleted"]))
    for name, err in result["failed"]:
        lines.append(f"❌ “{name}”删除失败：{err}")
    await safe_send(bot, event, "\n".join(lines))


@add_item_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    if not is_manager(await get_role(bot, event)):
        await safe_send(bot, event, "❌ 仅群主或管理员可增添物品")
        return

    try:
        set_name, item_names = parse_set_items(args.extract_plain_text())
    except ItemSetParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await ensure_group_schema(data_group_id(event))
    try:
        result = await add_items(data_group_id(event), set_name, item_names)
    except ItemSetError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    lines = []
    if result["added"]:
        lines.append("✅ 已加入：" + "、".join(result["added"]))
    if result["existed"]:
        lines.append("ℹ️ 已在集合中（自动去重）：" + "、".join(result["existed"]))
    for name, err in result["failed"]:
        lines.append(f"❌ “{name}”：{err}")
    await safe_send(bot, event, "\n".join(lines) or "没有变化")


@remove_item_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    if not is_manager(await get_role(bot, event)):
        await safe_send(bot, event, "❌ 仅群主或管理员可移除物品")
        return

    try:
        set_name, item_names = parse_set_items(args.extract_plain_text())
    except ItemSetParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await ensure_group_schema(data_group_id(event))
    try:
        result = await remove_items(data_group_id(event), set_name, item_names)
    except ItemSetError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    lines = []
    if result["removed"]:
        lines.append("✅ 已移除：" + "、".join(result["removed"]))
    for name, err in result["missing"]:
        lines.append(f"ℹ️ “{name}”{err}")
    await safe_send(bot, event, "\n".join(lines) or "没有变化")


@draw_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    try:
        req = parse_draw_args(args.extract_plain_text())
    except ItemSetParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await ensure_group_schema(data_group_id(event))
    try:
        results = await draw_items(
            data_group_id(event), req.set_name, req.count, req.replace
        )
    except ItemSetError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    # 纯结果、<< 连接，方便直接复制粘贴；不重复超量时已在数据层截断
    await safe_send(bot, event, "<<".join(results))


@draw_reward_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    is_mgr = is_manager(await get_role(bot, event))
    at_qq, text = extract_at_and_text(args)

    target_hash = owner_hash_of(event.user_id)
    target_label = "你"
    if at_qq is not None and at_qq != event.user_id:
        if not is_mgr:
            await safe_send(bot, event, "❌ 仅管理员可代他人抽取奖励")
            return
        target_hash = owner_hash_of(at_qq)
        target_label = "对方"

    try:
        req = parse_draw_args(text)
    except ItemSetParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await ensure_group_schema(data_group_id(event))
    try:
        results = await draw_items(
            data_group_id(event), req.set_name, req.count, req.replace
        )
    except ItemSetError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    # 抽取不扣减物品集，入包为幂等累加；同名结果由背包层堆叠
    await add_entries(
        data_group_id(event), target_hash, [(name, 1) for name in results]
    )

    counts: dict[str, int] = {}
    for name in results:
        counts[name] = counts.get(name, 0) + 1
    summary = "、".join(
        f"{name}*{qty}" if qty > 1 else name for name, qty in counts.items()
    )

    if target_label == "你":
        await safe_send(bot, event, f"🎁 抽取奖励已放入背包：{summary}")
    else:
        await safe_send(bot, event, f"🎁 已为{target_label}抽取并放入背包：{summary}")
