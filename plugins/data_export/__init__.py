"""/导出数据：管理员触发的全群数据导出。

- 群聊：群主 / 管理员可用；
- 私聊：需先 ``/切换群`` 绑定，且为该群管理员（命令不在普通成员白名单，
  ``private_scope`` 已先行拦截，这里再做一次服务端校验）；
- 每群每个自然日限成功导出一次，超级管理员不受限、且调试导出不占用群配额；
- 命令只入队，合成与发送由 :mod:`common.export.manager` 的 5 并发池异步完成。
"""

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Bot, MessageEvent

from common import safe_send
from common.audit import get_context
from common.db.export_repo import exported_on_date, get_export_state
from common.db.manager import ensure_group_schema
from common.export.manager import (
    ExportAlreadyRunning,
    ExportJob,
    export_manager,
)
from common.permission import get_role, is_manager, is_superuser
from common.scope import ScopeError, data_group_id

export_data_cmd = on_command("导出数据", priority=5, block=True)


@export_data_cmd.handle()
async def _(bot: Bot, event: MessageEvent):
    try:
        group_id = data_group_id(event)
    except ScopeError:
        await safe_send(bot, event, "❌ 请先 /切换群 <群号>")
        return

    superuser = is_superuser(event.user_id)
    role = await get_role(bot, event)
    if not superuser and not is_manager(role):
        await safe_send(bot, event, "❌ 仅管理员可导出")
        return

    # 旧群库可能还没有 last_export_at 等新列，导出前先跑幂等迁移。
    await ensure_group_schema(group_id)

    try:
        state = await get_export_state(group_id)
    except ValueError:
        await safe_send(bot, event, "❌ 该群未初始化")
        return

    if not superuser and exported_on_date(state.last_export_at):
        await safe_send(bot, event, "❌ 本群今天已导出，每天限一次")
        return

    if export_manager.is_active(group_id):
        await safe_send(bot, event, "⏳ 已有导出任务进行中")
        return

    job = ExportJob(
        group_id=group_id,
        group_name=state.group_name,
        user_id=event.user_id,
        bot=bot,
        event=event,
        is_superuser=superuser,
        audit_context=get_context(),
    )
    try:
        pending = await export_manager.enqueue(job)
    except ExportAlreadyRunning:
        await safe_send(bot, event, "⏳ 已有导出任务进行中")
        return

    await safe_send(
        bot,
        event,
        f"📦 导出任务已入队，前方排队：{pending} 个；群数据较多时请耐心等待。",
    )
