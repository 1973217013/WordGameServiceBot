from nonebot import on_command
from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent
from nonebot.params import CommandArg

from common import safe_send
from common.db import ensure_group_schema
from common.db.template_repo import (
    TemplateError,
    create_template,
    delete_template,
    get_template_detail,
    list_template_names,
)
from common.permission import get_role, is_manager
from common.scope import data_group_id

create_cmd = on_command("新建角色卡模板", priority=5, block=True)
view_cmd = on_command("查看角色卡模板", priority=5, block=True)
delete_cmd = on_command("删除角色卡模板", priority=5, block=True)


@create_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    if not is_manager(await get_role(bot, event)):
        await safe_send(bot, event, "❌ 仅群主或管理员可新建角色卡模板")
        return

    all_lines = args.extract_plain_text().splitlines()
    first_idx = next(
        (i for i, line in enumerate(all_lines) if line.strip()), None
    )
    if first_idx is None:
        await safe_send(bot, event, "❌ 第一行需填写模板昵称，其后填写模板内容")
        return

    nickname = all_lines[first_idx].strip()
    content = "\n".join(all_lines[first_idx + 1 :]).strip()

    await ensure_group_schema(data_group_id(event))
    try:
        await create_template(data_group_id(event), nickname, content)
    except TemplateError as e:
        await safe_send(bot, event, f"❌ {e}")
        return
    await safe_send(bot, event, f"✅ 角色卡模板“{nickname}”已保存")


@delete_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    if not is_manager(await get_role(bot, event)):
        await safe_send(bot, event, "❌ 仅群主或管理员可删除角色卡模板")
        return

    nickname = args.extract_plain_text().strip()
    if not nickname:
        await safe_send(bot, event, "❌ 请在命令后填写要删除的角色卡模板昵称")
        return

    await ensure_group_schema(data_group_id(event))
    try:
        await delete_template(data_group_id(event), nickname)
    except TemplateError as e:
        await safe_send(bot, event, f"❌ {e}")
        return
    await safe_send(bot, event, f"✅ 角色卡模板“{nickname}”已删除")


@view_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    nickname = args.extract_plain_text().strip()

    try:
        if not nickname:
            names = await list_template_names(data_group_id(event))
            if not names:
                await safe_send(bot, event, "当前群还没有角色卡模板")
                return
            await safe_send(
                bot, event, "📋 角色卡模板列表：\n" + "\n".join(f"· {n}" for n in names)
            )
            return

        label, lines = await get_template_detail(data_group_id(event), nickname)
        body = "\n".join(lines) if lines else "（空模板）"
        await safe_send(bot, event, f"📋 {label}\n{body}")
    except TemplateError as e:
        await safe_send(bot, event, f"❌ {e}")
