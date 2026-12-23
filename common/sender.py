from nonebot.adapters import Bot, Event

from common.send_queue import enqueue_send


async def safe_send(bot: Bot, event: Event, message) -> None:
    """统一发送入口：消息进入全局发送队列，按配置间隔串行发出。

    注意：入队成功即返回，不代表消息已经发送完成；发送阶段的异常由
    队列 worker 捕获并记录日志，调用方无法再用 try/except 捕获。
    """
    await enqueue_send(bot, event, message)
