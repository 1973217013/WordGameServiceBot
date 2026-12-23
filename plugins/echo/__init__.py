from nonebot import on_command, on_message, logger
from nonebot.adapters.onebot.v11 import Bot, MessageEvent

from common import safe_send

# 双向链路验证：发送 /ping 回复 pong
ping = on_command("ping")


@ping.handle()
async def _(bot: Bot, event: MessageEvent):
    await safe_send(bot, event, "pong")


# 接收所有消息，仅打印不回复
recv = on_message(priority=99, block=False)


@recv.handle()
async def _(event: MessageEvent):
    logger.info(
        "收到消息 | 会话: {} | 用户: {} | 内容: {}",
        getattr(event, "group_id", "私聊"),
        event.user_id,
        event.get_plaintext(),
    )
