import hashlib
import re

from nonebot import on_command, on_message
from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent
from nonebot.params import CommandArg

from common import safe_send
from common.db.card_repo import (
    CardError,
    create_card,
    delete_card,
    get_card,
    get_field_labels,
    list_card_overview,
    list_cards,
    render_card_data,
    update_card,
)
from common.db.manager import ensure_group_schema
from common.permission import get_role, is_manager
from common.scope import current_group_id, data_group_id
from plugins.robot_middleware.card_parser import (
    parse_filled_card,
    split_create_prefix,
)
from plugins.robot_middleware.group_user_resolver import (
    extract_at_and_text,
    resolve_text_user,
)
from plugins.robot_middleware.path_locator import FieldPathError
from plugins.robot_middleware.state_target_parser import StateTargetError
from plugins.robot_middleware.template_parser import TemplateParseError
from plugins.card_manager.target_resolver import (
    UpdateTargetError,
    resolve_update_target,
)


def _owner_hash(user_id: int) -> str:
    return hashlib.md5(str(user_id).encode("utf-8")).hexdigest()


create_card_cmd = on_command("新建角色卡", priority=5, block=True)
view_card_cmd = on_command("查看角色卡", priority=5, block=True)
update_card_cmd = on_command("修改角色卡", priority=5, block=True)
delete_card_cmd = on_command("删除角色卡", priority=5, block=True)
player_list_cmd = on_command("玩家列表", priority=5, block=True)
delete_confirm_watcher = on_message(priority=4, block=False)

pending_card_delete: dict[int, dict] = {}


@create_card_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    # @ 由消息段提取（不占文本）；目标前缀只可能在首行“用户>>卡名”。
    at_qq, raw_text = extract_at_and_text(args)
    all_lines = raw_text.splitlines()
    first_idx = next(
        (i for i, line in enumerate(all_lines) if line.strip()), None
    )
    if first_idx is None:
        await safe_send(bot, event, "❌ 第一行需填写角色卡名，其后按模板填写字段")
        return

    target_text, card_name = split_create_prefix(all_lines[first_idx])
    body = "\n".join(all_lines[first_idx + 1:]).strip()

    await ensure_group_schema(data_group_id(event))

    is_mgr = is_manager(await get_role(bot, event))
    my_hash = _owner_hash(event.user_id)
    owner_hash = my_hash
    target_label: str | None = None  # None 表示为创建者本人建卡

    if at_qq is not None and at_qq != event.user_id:
        if not is_mgr:
            await safe_send(bot, event, "❌ 仅管理员可为他人新建角色卡")
            return
        owner_hash = _owner_hash(at_qq)
        target_label = "指定成员"
    elif target_text is not None:
        if not is_mgr:
            await safe_send(
                bot, event,
                "❌ 仅管理员可用“群昵称>>卡名”为他人新建角色卡",
            )
            return
        try:
            owner_hash = await resolve_text_user(bot, event, target_text)
        except StateTargetError as e:
            await safe_send(bot, event, f"❌ {e}")
            return
        target_label = target_text

    if not card_name:
        await safe_send(bot, event, "❌ 第一行需填写角色卡名，其后按模板填写字段")
        return

    # 代他人创建时提前给出准确提示（repo 的一人一卡报错以“你”为主语，
    # 直接透传给管理员会误以为是操作者本人已有卡）；最终约束仍在数据层。
    if owner_hash != my_hash:
        existing = await list_cards(data_group_id(event), owner_hash)
        if existing:
            await safe_send(
                bot,
                event,
                f"❌ 该成员在本群已有角色卡“{existing[0]['name']}”，"
                "当前规则为一人一卡，无法为其重复创建",
            )
            return

    known_labels = await get_field_labels(data_group_id(event))
    try:
        filled = parse_filled_card(body, known_labels or None)
    except TemplateParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    try:
        await create_card(data_group_id(event), card_name, owner_hash, filled)
    except CardError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    if target_label:
        await safe_send(
            bot, event, f"✅ 已为{target_label}创建角色卡“{card_name}”"
        )
    else:
        await safe_send(bot, event, f"✅ 角色卡“{card_name}”已创建")


@update_card_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    raw = args.extract_plain_text().strip()
    if not raw:
        await safe_send(
            bot, event, "❌ 格式：/修改角色卡 [卡名>>]路径>字段 新值"
        )
        return

    # 规整 > 两侧空格（连续的 >> 保持不变），第一个空格即地址与新值分界
    compact = re.sub(r"\s*>\s*", ">", raw)
    addr, _, new_value = compact.partition(" ")
    if not new_value.strip():
        await safe_send(
            bot, event, "❌ 缺少新值，格式：/修改角色卡 [卡名>>]路径>字段 新值"
        )
        return

    if not addr.strip():
        await safe_send(bot, event, "❌ 字段路径为空")
        return

    manager = is_manager(await get_role(bot, event))
    my_hash = _owner_hash(event.user_id)
    all_cards = await list_cards(data_group_id(event), None)

    try:
        card_name, field_path = resolve_update_target(
            all_cards, my_hash, manager, addr
        )
    except UpdateTargetError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    try:
        result = await update_card(
            data_group_id(event), card_name, field_path, new_value
        )
    except (CardError, FieldPathError) as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await safe_send(
        bot,
        event,
        f"✅ 已修改 {result['name']} 的 {result['field']}\n新值：{result['value']}",
    )


@view_card_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    manager = is_manager(await get_role(bot, event))
    owner_hash = _owner_hash(event.user_id)
    target = args.extract_plain_text().strip()

    if target:
        card = await get_card(data_group_id(event), target)
        if not manager and card["owner_hash"] != owner_hash:
            await safe_send(bot, event, "❌ 你无权查看他人的角色卡")
            return
        body = "\n".join(render_card_data(card["data"]))
        await safe_send(bot, event, f"📋 {card['name']}\n{body}")
        return

    cards = await list_cards(data_group_id(event), None if manager else owner_hash)
    if not cards:
        await safe_send(
            bot, event,
            "当前群还没有角色卡" if manager else "你在本群还没有角色卡",
        )
        return

    # 普通用户名下仅一张（当前一人一卡），直接展示详情
    if not manager and len(cards) == 1:
        card = await get_card(data_group_id(event), cards[0]["name"])
        body = "\n".join(render_card_data(card["data"]))
        await safe_send(bot, event, f"📋 {card['name']}\n{body}")
        return

    scope = "当前群角色卡" if manager else "你的角色卡"
    await safe_send(
        bot, event,
        f"📋 {scope}列表：\n" + "\n".join(f"· {c['name']}" for c in cards),
    )


@player_list_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    # 玩家列表对所有群成员公开（按角色卡列出角色名与群昵称）
    await ensure_group_schema(data_group_id(event))
    raw = args.extract_plain_text().strip()
    template_name = raw.splitlines()[0].strip() if raw else ""

    try:
        rows = await list_card_overview(
            data_group_id(event), template_name or None
        )
    except CardError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    if not rows:
        if template_name:
            await safe_send(bot, event, f"模板“{template_name}”下还没有玩家创建角色卡")
        else:
            await safe_send(bot, event, "当前群还没有玩家创建角色卡")
        return

    # owner_hash 为 MD5 不可逆，用群成员列表反查群名片/昵称；已退群显示占位
    try:
        members = await bot.get_group_member_list(group_id=current_group_id(event))
        name_map = {
            _owner_hash(m["user_id"]): (m.get("card") or m.get("nickname") or "")
            for m in members
        }
    except Exception:
        name_map = {}

    groups: dict[str, list[tuple[str, str]]] = {}
    order: list[str] = []
    for row in rows:
        tpl = row["template_label"]
        if tpl not in groups:
            groups[tpl] = []
            order.append(tpl)
        player = name_map.get(row["owner_hash"]) or "已退群/未知成员"
        groups[tpl].append((row["name"], player))

    lines = ["👥 玩家列表（按角色卡）"]
    for tpl in order:
        members_in_tpl = groups[tpl]
        lines.append(f"【{tpl}】{len(members_in_tpl)} 人")
        for card_name, player in members_in_tpl:
            lines.append(f"· {card_name} — {player}")

    await safe_send(bot, event, "\n".join(lines))


@delete_card_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    target = args.extract_plain_text().strip()
    if not target:
        await safe_send(bot, event, "❌ 请在命令后填写要删除的角色卡名")
        return

    await ensure_group_schema(data_group_id(event))
    manager = is_manager(await get_role(bot, event))
    card = await get_card(data_group_id(event), target)

    if not manager and card["owner_hash"] != _owner_hash(event.user_id):
        await safe_send(bot, event, "❌ 你无权删除他人的角色卡")
        return

    pending_card_delete[data_group_id(event)] = {
        "user_id": event.user_id,
        "card_name": target,
    }
    await safe_send(
        bot, event,
        f"⚠️ 确认删除角色卡“{target}”？此操作不可恢复。\n"
        "请回复“确认”执行删除，回复“取消”放弃。",
    )


@delete_confirm_watcher.handle()
async def _(bot: Bot, event: MessageEvent):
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
        await safe_send(bot, event, "已取消删除，角色卡未改动")
        return

    card_name = pending["card_name"]
    try:
        await delete_card(data_group_id(event), card_name)
    except CardError as e:
        await safe_send(bot, event, f"❌ {e}")
        return
    await safe_send(bot, event, f"✅ 角色卡“{card_name}”已删除")
