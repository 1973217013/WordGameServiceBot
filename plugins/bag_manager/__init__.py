"""玩家背包命令：初始化 / 查看 / 添加 / 丢弃 / 使用 / 设置 / 清空 / 给予 / 对他人使用。

- 背包默认归属玩家本人；初始化、添加、丢弃、使用、给予、清空自己对所有成员开放；
- 管理员可通过 ``@某人`` 或 ``群昵称/角色卡名>>`` 对他人背包进行
  查看、添加、丢弃、设置数量、清空（不能代他人“使用”）；
- 给予 / 对他人使用是玩家主动以自己背包为来源、指向他人的操作，普通成员可用；
- 添加、丢弃、给予用 ``<<`` 批量，数量写作 ``名字*n``（省略为 1）；
- 使用 / 对他人使用用逗号批量；物品的 ``<影响>`` 会真正执行，
  带 ``<不消耗>`` 标记的物品使用后不扣除；整批数量不足或效果失败会回滚。

背包允许存放未在物品模板中定义的名字（仅名字与数量）。
"""

from nonebot import on_command, on_message
from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent
from nonebot.params import CommandArg

from common import safe_send
from common.db.bag_repo import (
    BagError,
    add_entries,
    clear_bag,
    drop_entries,
    get_items,
    init_bag,
    set_qty,
    transfer_entries,
    use_entries,
    use_on_target,
)
from common.db.manager import ensure_group_schema
from common.permission import get_role, is_manager
from common.scope import current_group_id, data_group_id
from plugins.robot_middleware.bag_parser import (
    BagParseError,
    parse_caret_batch,
    parse_comma_batch,
    parse_set_entry,
    split_target_prefix,
)
from plugins.robot_middleware.group_user_resolver import (
    extract_at_and_text,
    owner_hash_of,
    resolve_text_user,
)
from plugins.robot_middleware.state_target_parser import StateTargetError

init_bag_cmd = on_command("初始化背包", priority=5, block=True)
view_bag_cmd = on_command("查看背包", priority=5, block=True)
add_bag_cmd = on_command("添加物品", priority=5, block=True)
drop_bag_cmd = on_command("丢弃物品", priority=5, block=True)
use_bag_cmd = on_command("使用物品", priority=5, block=True)
set_bag_cmd = on_command("设置背包物品", priority=5, block=True)
clear_bag_cmd = on_command("清空背包", priority=5, block=True)
give_bag_cmd = on_command("给予物品", priority=5, block=True)
use_on_other_cmd = on_command("对他人使用", priority=5, block=True)

# 清空背包的二次确认会话：group_id -> {user_id, target_hash, label}
pending_clear: dict[int, dict] = {}
clear_confirm_watcher = on_message(priority=4, block=False)


def _entry_text(entries) -> str:
    return "、".join(
        f"{e.name}*{e.qty}" if e.qty > 1 else e.name for e in entries
    )


def _render_items(items: dict[str, int]) -> str:
    if not items:
        return "背包是空的"
    lines = []
    for name, qty in items.items():
        lines.append(f"· {name}" + (f"*{qty}" if qty > 1 else ""))
    return "\n".join(lines)


async def _resolve_target(
    bot: Bot,
    event: MessageEvent,
    is_mgr: bool,
    at_qq: int | None,
    text: str,
    *,
    allow_other_for_all: bool,
):
    """解析背包命令的目标所有者与剥离目标后的参数文本。

    返回 ``(owner_hash, label, arg_text, error)``；``error`` 非空时其余值为 None。

    - ``allow_other_for_all=False``（管理员调整类）：普通成员不能指定他人，
      且在解析昵称前直接拦截，避免探测群成员；
    - ``allow_other_for_all=True``（给予/对他人使用）：普通成员也可指向他人，
      物品来源由调用方固定为本人，目标 owner 仅作接收/效果承受者。
    """
    my_hash = owner_hash_of(event.user_id)
    restricted = (not allow_other_for_all) and (not is_mgr)

    if at_qq is not None:
        if at_qq == event.user_id:
            return my_hash, "你自己", text.strip(), None
        if restricted:
            return None, None, None, "仅管理员可对他人背包执行该操作"
        return owner_hash_of(at_qq), "对方", text.strip(), None

    segment, rest = split_target_prefix(text)
    if segment:
        if restricted:
            return None, None, None, "仅管理员可用“用户>>”指定他人背包"
        try:
            target_hash = await resolve_text_user(bot, event, segment)
        except StateTargetError as e:
            return None, None, None, str(e)
        label = "你自己" if target_hash == my_hash else segment
        return target_hash, label, rest, None

    return my_hash, "你自己", text.strip(), None


@init_bag_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    created = await init_bag(data_group_id(event), owner_hash_of(event.user_id))
    if created:
        await safe_send(bot, event, "✅ 背包已初始化，用 /添加物品 放入物品")
    else:
        await safe_send(bot, event, "你的背包已经初始化过了")


@view_bag_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    is_mgr = is_manager(await get_role(bot, event))
    at_qq, text = extract_at_and_text(args)

    owner_hash = owner_hash_of(event.user_id)
    title = "🎒 我的背包"

    if at_qq is not None and at_qq != event.user_id:
        if not is_mgr:
            await safe_send(bot, event, "❌ 仅管理员可查看他人背包")
            return
        owner_hash = owner_hash_of(at_qq)
        title = "🎒 TA的背包"
    elif is_mgr:
        segment, _ = split_target_prefix(text)
        if segment:
            try:
                owner_hash = await resolve_text_user(bot, event, segment)
            except StateTargetError as e:
                await safe_send(bot, event, f"❌ {e}")
                return
            title = f"🎒 {segment} 的背包"

    items = await get_items(data_group_id(event), owner_hash)
    await safe_send(bot, event, f"{title}\n{_render_items(items)}")


@add_bag_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    is_mgr = is_manager(await get_role(bot, event))
    at_qq, text = extract_at_and_text(args)
    owner, label, arg, err = await _resolve_target(
        bot, event, is_mgr, at_qq, text, allow_other_for_all=False
    )
    if err:
        await safe_send(bot, event, f"❌ {err}")
        return

    try:
        entries = parse_caret_batch(arg)
    except BagParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await add_entries(
        data_group_id(event), owner, [(e.name, e.qty) for e in entries]
    )
    prefix = "已放入你的背包" if label == "你自己" else f"已放入 {label} 的背包"
    await safe_send(bot, event, f"✅ {prefix}：{_entry_text(entries)}")


@drop_bag_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    is_mgr = is_manager(await get_role(bot, event))
    at_qq, text = extract_at_and_text(args)
    owner, label, arg, err = await _resolve_target(
        bot, event, is_mgr, at_qq, text, allow_other_for_all=False
    )
    if err:
        await safe_send(bot, event, f"❌ {err}")
        return

    try:
        entries = parse_caret_batch(arg)
    except BagParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    try:
        await drop_entries(
            data_group_id(event), owner, [(e.name, e.qty) for e in entries]
        )
    except BagError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    prefix = "已从你的背包丢弃" if label == "你自己" else f"已从 {label} 的背包丢弃"
    await safe_send(bot, event, f"🗑️ {prefix}：{_entry_text(entries)}")


@set_bag_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    if not is_manager(await get_role(bot, event)):
        await safe_send(bot, event, "❌ 仅管理员可直接设置背包物品数量")
        return

    await ensure_group_schema(data_group_id(event))
    at_qq, text = extract_at_and_text(args)
    owner, label, arg, err = await _resolve_target(
        bot, event, True, at_qq, text, allow_other_for_all=False
    )
    if err:
        await safe_send(bot, event, f"❌ {err}")
        return

    try:
        entry = parse_set_entry(arg)
    except BagParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    result = await set_qty(data_group_id(event), owner, entry.name, entry.qty)
    if result["qty"] == 0:
        await safe_send(
            bot, event, f"✅ 已清除 {label} 背包中的“{entry.name}”"
        )
    else:
        await safe_send(
            bot,
            event,
            f"✅ 已将 {label} 背包中“{entry.name}”的数量设为 {result['qty']}",
        )


@clear_bag_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    is_mgr = is_manager(await get_role(bot, event))
    at_qq, text = extract_at_and_text(args)
    owner, label, arg, err = await _resolve_target(
        bot, event, is_mgr, at_qq, text, allow_other_for_all=False
    )
    if err:
        await safe_send(bot, event, f"❌ {err}")
        return

    if arg:
        await safe_send(
            bot,
            event,
            "❌ 清空背包不指定物品；只清某物品请用 /丢弃物品，"
            "或用 /设置背包物品 物品,0",
        )
        return

    pending_clear[data_group_id(event)] = {
        "user_id": event.user_id,
        "target_hash": owner,
        "label": label,
    }
    target_desc = "你自己的背包" if label == "你自己" else f"{label} 的背包"
    await safe_send(
        bot,
        event,
        f"⚠️ 确认清空{target_desc}？全部物品将被移除且不可恢复。\n"
        "请回复“确认”执行，回复“取消”放弃。",
    )


@clear_confirm_watcher.handle()
async def _(bot: Bot, event: MessageEvent):
    text = event.get_plaintext().strip()
    if text not in ("确认", "取消"):
        return
    gid = current_group_id(event)
    pending = pending_clear.get(gid) if gid is not None else None
    if not pending:
        return
    if pending["user_id"] != event.user_id:
        await safe_send(bot, event, "❌ 仅发起清空的本人可确认或取消")
        return

    pending_clear.pop(gid, None)
    if text == "取消":
        await safe_send(bot, event, "已取消清空，背包未改动")
        return

    summary = await clear_bag(data_group_id(event), pending["target_hash"])
    label = pending["label"]
    scope = "你的背包" if label == "你自己" else f"{label} 的背包"
    await safe_send(
        bot,
        event,
        f"🧹 已清空{scope}：移除 {summary['kinds']} 种、"
        f"共 {summary['total']} 个物品",
    )


@give_bag_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    at_qq, text = extract_at_and_text(args)
    if at_qq is None and split_target_prefix(text)[0] is None:
        await safe_send(
            bot, event,
            "❌ 请指定给予对象：@某人 或 角色卡名>>物品，如 /给予物品 张三>>血瓶*2",
        )
        return
    owner, label, arg, err = await _resolve_target(
        bot, event, False, at_qq, text, allow_other_for_all=True
    )
    if err:
        await safe_send(bot, event, f"❌ {err}")
        return

    my_hash = owner_hash_of(event.user_id)
    if owner == my_hash:
        await safe_send(
            bot, event,
            "❌ 不能给予自己；放入自己背包请用 /添加物品",
        )
        return

    try:
        entries = parse_caret_batch(arg)
    except BagParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    try:
        await transfer_entries(
            data_group_id(event),
            my_hash,
            owner,
            [(e.name, e.qty) for e in entries],
        )
    except BagError as e:
        await safe_send(bot, event, f"❌ {e}（本次给予已全部取消）")
        return

    await safe_send(
        bot, event, f"🤝 已给予 {label}：{_entry_text(entries)}"
    )


@use_bag_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    try:
        entries = parse_comma_batch(args.extract_plain_text())
    except BagParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await ensure_group_schema(data_group_id(event))
    try:
        result = await use_entries(
            data_group_id(event),
            owner_hash_of(event.user_id),
            [(e.name, e.qty) for e in entries],
        )
    except BagError as e:
        await safe_send(bot, event, f"❌ {e}（本次使用已全部取消，未扣除物品）")
        return

    lines = [f"✅ 使用：" + "、".join(result["used"])]
    lines.extend(result["effects"])

    if result["no_consume"]:
        lines.append("♻️ 不消耗：" + "、".join(result["no_consume"]))
    if result["no_effect"]:
        lines.append("ℹ️ 没有可触发的效果：" + "、".join(result["no_effect"]))

    await safe_send(bot, event, "\n".join(lines))


@use_on_other_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    at_qq, text = extract_at_and_text(args)
    if at_qq is None and split_target_prefix(text)[0] is None:
        await safe_send(
            bot, event,
            "❌ 请指定使用对象：@某人 或 角色卡名>>物品；对自己使用请直接用 /使用物品",
        )
        return
    target, label, arg, err = await _resolve_target(
        bot, event, False, at_qq, text, allow_other_for_all=True
    )
    if err:
        await safe_send(bot, event, f"❌ {err}")
        return

    my_hash = owner_hash_of(event.user_id)
    if target == my_hash:
        await safe_send(
            bot, event,
            "❌ 对自己使用请直接用 /使用物品；对他人使用需指定 @某人 或 “用户>>”",
        )
        return

    try:
        entries = parse_comma_batch(arg)
    except BagParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    try:
        # 物品从发起者背包扣除，<影响> 作用于目标玩家
        result = await use_on_target(
            data_group_id(event),
            my_hash,
            target,
            [(e.name, e.qty) for e in entries],
        )
    except BagError as e:
        await safe_send(
            bot, event, f"❌ {e}（本次使用已全部取消，未扣除物品）"
        )
        return

    lines = [f"✅ 对 {label} 使用：" + "、".join(result["used"])]
    lines.extend(result["effects"])
    if result["no_consume"]:
        lines.append("♻️ 不消耗：" + "、".join(result["no_consume"]))
    if result["no_effect"]:
        lines.append("ℹ️ 没有可触发的效果：" + "、".join(result["no_effect"]))

    await safe_send(bot, event, "\n".join(lines))
