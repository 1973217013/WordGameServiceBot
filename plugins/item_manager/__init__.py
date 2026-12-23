"""物品模板命令：新增 / 查看 / 修改 / 删除物品。

- 新增、修改、删除仅群主或管理员；查看对所有群成员开放。
- 新增与删除支持用 ``<<`` 批量：
  - 新增：``<<`` 分隔多段物品定义（每段首行物品名，其后为结构）；
  - 删除：``/删除物品 血瓶<<蓝瓶``。
- 修改、查看为单条：
  - 修改：``/修改物品 物品名`` 后粘贴完整新定义，**整段覆盖**；
  - 查看：无参列全部物品，带物品名看单个详情。

``<影响>`` 字段只在新增/修改时预编译保存，实际效果由背包 ``/使用物品`` 触发。
"""

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent
from nonebot.params import CommandArg

from common import safe_send
from common.db.item_repo import (
    ItemError,
    create_items,
    delete_items,
    get_item_detail,
    list_items,
    replace_item,
)
from common.db.manager import ensure_group_schema
from common.permission import get_role, is_manager
from common.scope import data_group_id
from plugins.robot_middleware.item_compiler import (
    ItemCompileError,
    parse_replace_request,
    split_item_segments,
)

create_item_cmd = on_command("新增物品", priority=5, block=True)
view_item_cmd = on_command("查看物品", priority=5, block=True)
update_item_cmd = on_command("修改物品", priority=5, block=True)
delete_item_cmd = on_command("删除物品", priority=5, block=True)


@create_item_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    if not is_manager(await get_role(bot, event)):
        await safe_send(bot, event, "❌ 仅群主或管理员可新增物品")
        return

    segments = split_item_segments(args.extract_plain_text())
    if not segments:
        await safe_send(
            bot, event,
            "❌ 格式：/新增物品 首行物品名，其后用 # 标题与字段编写结构；"
            "多个物品可用 << 分隔",
        )
        return

    await ensure_group_schema(data_group_id(event))
    result = await create_items(data_group_id(event), segments)

    lines = []
    if result["created"]:
        lines.append("✅ 已新增物品：" + "、".join(result["created"]))
    for name, err in result["failed"]:
        lines.append(f"❌ “{name}”新增失败：{err}")
    await safe_send(bot, event, "\n".join(lines))


@view_item_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    raw = args.extract_plain_text().strip()
    name = raw.splitlines()[0].strip() if raw else ""

    try:
        if not name:
            names = await list_items(data_group_id(event))
            if not names:
                await safe_send(bot, event, "当前群还没有物品")
                return
            await safe_send(
                bot, event,
                "📦 物品列表：\n" + "\n".join(f"· {n}" for n in names),
            )
            return

        label, lines = await get_item_detail(data_group_id(event), name)
        body = "\n".join(lines) if lines else "（空物品）"
        await safe_send(bot, event, f"📦 {label}\n{body}")
    except ItemError as e:
        await safe_send(bot, event, f"❌ {e}")


@update_item_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    if not is_manager(await get_role(bot, event)):
        await safe_send(bot, event, "❌ 仅群主或管理员可修改物品")
        return

    raw = args.extract_plain_text()
    try:
        item_name, content = parse_replace_request(raw)
    except ItemCompileError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await ensure_group_schema(data_group_id(event))
    try:
        result = await replace_item(data_group_id(event), item_name, content)
    except ItemError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    effect_count = result.get("fields", 0)
    effect_text = f"，{effect_count} 个 <影响>" if effect_count else ""
    no_consume = "，含 <不消耗>" if "no_consume" in result.get("flags", []) else ""
    await safe_send(
        bot,
        event,
        f"✅ 已整体覆盖物品“{result['item']}”的内容{effect_text}{no_consume}",
    )


@delete_item_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    if not is_manager(await get_role(bot, event)):
        await safe_send(bot, event, "❌ 仅群主或管理员可删除物品")
        return

    raw = args.extract_plain_text()
    names = [n.strip() for n in raw.split("<<") if n.strip()]
    if not names:
        await safe_send(
            bot, event, "❌ 请填写要删除的物品名，多个可用 << 分隔"
        )
        return

    await ensure_group_schema(data_group_id(event))
    result = await delete_items(data_group_id(event), names)

    lines = []
    if result["deleted"]:
        lines.append("✅ 已删除物品：" + "、".join(result["deleted"]))
    for name, err in result["failed"]:
        lines.append(f"❌ “{name}”删除失败：{err}")
    await safe_send(bot, event, "\n".join(lines))
