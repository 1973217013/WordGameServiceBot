"""为每条进入处理的消息设置审计上下文（只设置，不拦截、不判权限）。

真正落库由 ``group_connection`` 在写事务成功提交后完成，因此被
``init_guard`` 拦截或业务校验失败的请求不会留下审计行。

``asyncio.to_thread`` 会复制 ``contextvars``，所以在线程内的 repo 与
``group_connection`` 中可直接读到这里设置的上下文，无需逐层传参。
"""

from nonebot.adapters import Event
from nonebot.params import Command
from nonebot.message import run_preprocessor

from common.audit import build_context, set_context


@run_preprocessor
async def audit_context(
    event: Event,
    cmd: tuple[str, ...] | None = Command(),
) -> None:
    user_id = getattr(event, "user_id", None)
    if user_id is None:
        return

    command = cmd[0] if cmd else None
    text = event.get_plaintext()
    # 来源群号；私聊事件没有 group_id，由 build_context 归一化为 -1。
    group_id = getattr(event, "group_id", None)
    set_context(build_context(user_id, group_id, command, text))
