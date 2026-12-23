import re

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent
from nonebot.params import CommandArg

from common import safe_send
from common.db.manager import ensure_group_schema
from common.db.status_repo import (
    StatusError,
    create_status_template,
    delete_status_template,
    get_status_detail,
    list_status_names,
    update_status_field,
)
from common.permission import get_role, is_manager
from common.scope import data_group_id

create_status_cmd = on_command("新建状态表模板", priority=5, block=True)
view_status_cmd = on_command("查看状态表模板", priority=5, block=True)
update_status_cmd = on_command("修改状态表模板", priority=5, block=True)
delete_status_cmd = on_command("删除状态表模板", priority=5, block=True)


@create_status_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    if not is_manager(await get_role(bot, event)):
        await safe_send(bot, event, "❌ 仅群主或管理员可新建状态表模板")
        return

    all_lines = args.extract_plain_text().splitlines()
    first_idx = next(
        (i for i, line in enumerate(all_lines) if line.strip()), None
    )
    if first_idx is None:
        await safe_send(
            bot, event, "❌ 第一行需填写状态表模板昵称，其后填写模板内容"
        )
        return

    nickname = all_lines[first_idx].strip()
    content = "\n".join(all_lines[first_idx + 1:]).strip()

    await ensure_group_schema(data_group_id(event))
    try:
        await create_status_template(data_group_id(event), nickname, content)
    except StatusError as e:
        await safe_send(bot, event, f"❌ {e}")
        return
    await safe_send(bot, event, f"✅ 状态表模板“{nickname}”已保存")


@view_status_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    nickname = args.extract_plain_text().strip()

    try:
        if not nickname:
            names = await list_status_names(data_group_id(event))
            if not names:
                await safe_send(bot, event, "当前群还没有状态表模板")
                return
            await safe_send(
                bot, event,
                "📋 状态表模板列表：\n" + "\n".join(f"· {n}" for n in names),
            )
            return

        label, lines = await get_status_detail(data_group_id(event), nickname)
        body = "\n".join(lines) if lines else "（空模板）"
        await safe_send(bot, event, f"📋 {label}\n{body}")
    except StatusError as e:
        await safe_send(bot, event, f"❌ {e}")


@update_status_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    if not is_manager(await get_role(bot, event)):
        await safe_send(bot, event, "❌ 仅群主或管理员可修改状态表模板")
        return

    await ensure_group_schema(data_group_id(event))
    raw = args.extract_plain_text().strip()
    if not raw:
        await safe_send(
            bot, event, "❌ 格式：/修改状态表模板 模板名>>路径>字段 新声明"
        )
        return

    # 规整 > 两侧空格（连续 >> 保持不变），第一个空格即地址与新声明分界
    compact = re.sub(r"\s*>\s*", ">", raw)
    addr, _, new_decl = compact.partition(" ")
    new_decl = new_decl.strip()
    if not new_decl:
        await safe_send(
            bot, event,
            "❌ 缺少新声明，格式：/修改状态表模板 模板名>>路径>字段 新声明",
        )
        return

    if ">>" not in addr:
        await safe_send(
            bot, event, "❌ 请用 模板名>>路径 指定要修改的状态表模板与字段"
        )
        return

    template_name, _, field_path = addr.partition(">>")
    template_name = template_name.strip()
    field_path = field_path.strip()
    if not template_name or not field_path:
        await safe_send(
            bot, event, "❌ 格式：/修改状态表模板 模板名>>路径>字段 新声明"
        )
        return

    try:
        result = await update_status_field(
            data_group_id(event), template_name, field_path, new_decl
        )
    except StatusError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await safe_send(
        bot,
        event,
        f"✅ 已修改状态表模板“{result['template']}”的 {result['field']}\n"
        f"现在类型：{result['value_type']}，绑定：{result['bind_type']}",
    )


@delete_status_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    if not is_manager(await get_role(bot, event)):
        await safe_send(bot, event, "❌ 仅群主或管理员可删除状态表模板")
        return

    nickname = args.extract_plain_text().strip()
    if not nickname:
        await safe_send(bot, event, "❌ 请在命令后填写要删除的状态表模板昵称")
        return

    await ensure_group_schema(data_group_id(event))
    try:
        await delete_status_template(data_group_id(event), nickname)
    except StatusError as e:
        await safe_send(bot, event, f"❌ {e}")
        return
    await safe_send(bot, event, f"✅ 状态表模板“{nickname}”已删除")
