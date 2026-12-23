"""战斗图命令：二维坐标图、单位、标签与距离。

当前图模型（B 方案）：

- 每群可建多张图，群内至多一张“当前激活图”；除新建/切换/列表/按名查看外，
  单位、标签、距离命令都只作用于当前激活图，不支持 ``图名>>`` 前缀；
- ``/查看战斗图`` 是唯一会合成并发送图片的命令：写操作只回文本，避免频繁出图；
  带图名只临时渲染指定图，不改变激活态。

权限：

- 新建图、查看（含按名）、列表、距离、标签的添加/删除：所有成员；
- 切换激活图：仅管理员；
- 单位的添加/移动/删除、删除整张战斗图：该图创建者本人 + 管理员；
- 删除战斗图支持 ``<<`` 批量并需回复“确认”。
"""

import asyncio
import base64

from nonebot import on_command, on_message
from nonebot.adapters.onebot.v11 import (
    Bot,
    Message,
    MessageEvent,
    MessageSegment,
)
from nonebot.params import CommandArg

from common import safe_send
from common.db import battle_repo
from common.db.manager import ensure_group_schema
from common.permission import get_role, is_manager
from common.scope import current_group_id, data_group_id
from plugins.robot_middleware.battle_render import render_map_png
from plugins.robot_middleware.battle_parser import (
    BattleParseError,
    format_num,
    parse_create_map,
    parse_map_name,
    parse_name_batch,
    parse_optional_map_name,
    parse_point,
    parse_tag_batch,
    parse_two_tokens,
)
from plugins.robot_middleware.group_user_resolver import owner_hash_of

create_map_cmd = on_command("新建战斗图", priority=5, block=True)
switch_map_cmd = on_command("切换图", priority=5, block=True)
view_map_cmd = on_command("查看战斗图", priority=5, block=True)
list_map_cmd = on_command("战斗图列表", priority=5, block=True)
delete_map_cmd = on_command("删除战斗图", priority=5, block=True)

add_token_cmd = on_command("添加单位", priority=5, block=True)
move_token_cmd = on_command("移动单位", priority=5, block=True)
remove_token_cmd = on_command("删除单位", priority=5, block=True)

add_tag_cmd = on_command("添加标签", priority=5, block=True)
remove_tag_cmd = on_command("删除标签", priority=5, block=True)
distance_cmd = on_command("距离", priority=5, block=True)

# 删除战斗图二次确认：group_id -> {user_id, names}
pending_map_delete: dict[int, dict] = {}
delete_confirm_watcher = on_message(priority=4, block=False)


def _fmt_pair(unit: str, tag: str) -> str:
    return f"{unit}:{tag}"


# ---------------------------------------------------------------------------
# 图管理
# ---------------------------------------------------------------------------

@create_map_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    try:
        spec = parse_create_map(args.extract_plain_text())
    except BattleParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    try:
        result = await battle_repo.create_map(
            data_group_id(event),
            spec.name,
            spec.width,
            spec.height,
            owner_hash_of(event.user_id),
        )
    except battle_repo.BattleError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await safe_send(
        bot,
        event,
        f"✅ 已创建并切换到战斗图“{result['name']}”"
        f"（{format_num(result['width'])}×{format_num(result['height'])}）。\n"
        "用 /添加单位 名字,x,y 放置目标，完成后用 /查看战斗图 出图。",
    )


@switch_map_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    if not is_manager(await get_role(bot, event)):
        await safe_send(bot, event, "❌ 仅管理员可切换当前激活战斗图")
        return

    await ensure_group_schema(data_group_id(event))
    try:
        name = parse_map_name(args.extract_plain_text())
    except BattleParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    try:
        await battle_repo.activate_map(data_group_id(event), name)
    except battle_repo.BattleError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await safe_send(bot, event, f"✅ 当前战斗图已切换为“{name}”")


@view_map_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    try:
        name = parse_optional_map_name(args.extract_plain_text())
    except BattleParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    try:
        view = await battle_repo.view_map(data_group_id(event), name)
    except battle_repo.BattleError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    try:
        png = await asyncio.to_thread(render_map_png, view)
    except Exception as e:  # 渲染失败不应影响数据
        await safe_send(bot, event, f"❌ 战斗图渲染失败：{e}")
        return

    b64 = base64.b64encode(png).decode("ascii")
    active_tag = "（当前图）" if view["is_active"] else ""
    caption = (
        f"🗺️ {view['name']}{active_tag}  "
        f"{format_num(view['width'])}×{format_num(view['height'])}，"
        f"{len(view['tokens'])} 个单位"
    )
    message = MessageSegment.text(caption) + MessageSegment.image(
        f"base64://{b64}"
    )
    await safe_send(bot, event, message)


@list_map_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    maps = await battle_repo.list_maps(data_group_id(event))
    if not maps:
        await safe_send(
            bot, event, "当前群还没有战斗图，用 /新建战斗图 图名,宽*高 创建"
        )
        return

    try:
        members = await bot.get_group_member_list(group_id=current_group_id(event))
        name_map = {
            owner_hash_of(m["user_id"]): (m.get("card") or m.get("nickname") or "")
            for m in members
        }
    except Exception:
        name_map = {}

    lines = [f"🗺️ 战斗图列表（{len(maps)}）"]
    for m in maps:
        current = " [当前]" if m["is_active"] else ""
        creator = name_map.get(m["owner_hash"]) or "已退群/未知成员"
        lines.append(
            f"· {m['name']}{current}  "
            f"{format_num(m['width'])}×{format_num(m['height'])}，"
            f"{m['token_count']} 个单位 — {creator}"
        )
    await safe_send(bot, event, "\n".join(lines))


@delete_map_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    try:
        names = parse_name_batch(args.extract_plain_text(), "战斗图名")
    except BattleParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    is_mgr = is_manager(await get_role(bot, event))
    try:
        plan = await battle_repo.plan_delete_maps(
            data_group_id(event), names, owner_hash_of(event.user_id), is_mgr
        )
    except battle_repo.BattleError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    pending_map_delete[data_group_id(event)] = {
        "user_id": event.user_id,
        "names": names,
    }
    desc = "、".join(f"{p['name']}（{p['token_count']} 个单位）" for p in plan)
    await safe_send(
        bot,
        event,
        f"⚠️ 确认删除战斗图：{desc}？图内全部单位与标签将被移除且不可恢复。\n"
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
    pending = pending_map_delete.get(gid) if gid is not None else None
    if not pending:
        return
    if pending["user_id"] != event.user_id:
        await safe_send(bot, event, "❌ 仅发起删除的本人可确认或取消")
        return

    pending_map_delete.pop(gid, None)
    if text == "取消":
        await safe_send(bot, event, "已取消删除，战斗图未改动")
        return

    is_mgr = is_manager(await get_role(bot, event))
    try:
        result = await battle_repo.delete_maps(
            data_group_id(event),
            pending["names"],
            owner_hash_of(event.user_id),
            is_mgr,
        )
    except battle_repo.BattleError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await safe_send(
        bot, event, "🗑️ 已删除战斗图：" + "、".join(result["deleted"])
    )
    if result["deleted_active"]:
        await safe_send(
            bot, event, "被删除的图中包含当前激活图，当前已无激活图；"
            "请用 /切换图 指定一张，或 /新建战斗图 重建。"
        )


# ---------------------------------------------------------------------------
# 单位增 / 移 / 删
# ---------------------------------------------------------------------------

@add_token_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    try:
        point = parse_point(args.extract_plain_text(), "/添加单位")
    except BattleParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    is_mgr = is_manager(await get_role(bot, event))
    try:
        result = await battle_repo.add_token(
            data_group_id(event),
            point.name,
            point.x,
            point.y,
            owner_hash_of(event.user_id),
            is_mgr,
        )
    except battle_repo.BattleError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await safe_send(
        bot,
        event,
        f"✅ 已在“{result['map']}”添加单位 {result['name']}"
        f"（{format_num(result['x'])},{format_num(result['y'])}）",
    )


@move_token_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    try:
        point = parse_point(args.extract_plain_text(), "/移动单位")
    except BattleParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    is_mgr = is_manager(await get_role(bot, event))
    try:
        result = await battle_repo.move_token(
            data_group_id(event),
            point.name,
            point.x,
            point.y,
            owner_hash_of(event.user_id),
            is_mgr,
        )
    except battle_repo.BattleError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await safe_send(
        bot,
        event,
        f"✅ “{result['name']}”已移动到"
        f"（{format_num(result['x'])},{format_num(result['y'])}）",
    )


@remove_token_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    try:
        names = parse_name_batch(args.extract_plain_text(), "单位名")
    except BattleParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    is_mgr = is_manager(await get_role(bot, event))
    try:
        result = await battle_repo.remove_tokens(
            data_group_id(event), names, owner_hash_of(event.user_id), is_mgr
        )
    except battle_repo.BattleError as e:
        await safe_send(bot, event, f"❌ {e}（本次未删除任何单位）")
        return

    await safe_send(
        bot,
        event,
        f"🗑️ 已从“{result['map']}”删除 {result['count']} 个单位："
        + "、".join(result["removed"]),
    )


# ---------------------------------------------------------------------------
# 标签（全员）
# ---------------------------------------------------------------------------

@add_tag_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    try:
        entries = parse_tag_batch(args.extract_plain_text())
    except BattleParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    try:
        result = await battle_repo.add_tags(data_group_id(event), entries)
    except battle_repo.BattleError as e:
        await safe_send(bot, event, f"❌ {e}（本次未添加任何标签）")
        return

    lines = [f"✅ 已为“{result['map']}”添加 {len(result['added'])} 个标签"]
    if result["added"]:
        lines.append("新增：" + "、".join(_fmt_pair(u, t) for u, t in result["added"]))
    if result["skipped"]:
        lines.append(
            "已存在跳过："
            + "、".join(_fmt_pair(u, t) for u, t in result["skipped"])
        )
    await safe_send(bot, event, "\n".join(lines))


@remove_tag_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    try:
        entries = parse_tag_batch(args.extract_plain_text())
    except BattleParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    try:
        result = await battle_repo.remove_tags(data_group_id(event), entries)
    except battle_repo.BattleError as e:
        await safe_send(bot, event, f"❌ {e}（本次未删除任何标签）")
        return

    text = f"🧹 已从“{result['map']}”移除 {result['removed']} 个标签"
    if result["missing_tags"]:
        text += f"；{result['missing_tags']} 个标签原本不存在，已忽略"
    await safe_send(bot, event, text)


# ---------------------------------------------------------------------------
# 距离（全员，纯文本，不出图）
# ---------------------------------------------------------------------------

@distance_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    try:
        name_a, name_b = parse_two_tokens(args.extract_plain_text())
    except BattleParseError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    try:
        result = await battle_repo.distance(data_group_id(event), name_a, name_b)
    except battle_repo.BattleError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    value = format_num(round(result["distance"], 2))
    await safe_send(
        bot,
        event,
        f"📏 在“{result['map']}”中，{result['a']} 与 {result['b']} 的距离为 {value}",
    )
