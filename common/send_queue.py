"""全局消息发送队列。

所有回复经 ``safe_send`` 进入同一个 FIFO 队列，由唯一的 worker 协程
串行调用 ``bot.send``，每条发送完成后按配置间隔等待，实现全局限速。

设计说明：
- 单 worker 保证全局顺序与最小发送间隔，无需加锁；
- 队列有界，积压到上限后入队协程挂起，形成背压，避免无限堆积；
- 单条发送异常只记录日志，不杀死 worker；当前不自动重试，避免在
  风控/断连时加剧发送，后续可在此扩展退避重试或死信转存；
- worker 懒启动：首次入队时在当前事件循环创建，避免 common 被未执行
  nonebot.init() 的独立脚本导入时依赖驱动生命周期。
"""

import asyncio

from nonebot import logger
from nonebot.adapters import Bot, Event

from common.config import get_send_wait_seconds

# 待发送队列上限。正常速率（约 2 条/秒）下不会触及；
# 超过后 await put 会让命令处理协程等待，而不是继续吃内存。
MAX_PENDING = 1000

_queue: asyncio.Queue[tuple[Bot, Event, object]] | None = None
_worker_task: asyncio.Task[None] | None = None


def _get_queue() -> asyncio.Queue[tuple[Bot, Event, object]]:
    global _queue
    if _queue is None:
        _queue = asyncio.Queue(maxsize=MAX_PENDING)
    return _queue


def _ensure_worker() -> None:
    global _worker_task
    if _worker_task is None or _worker_task.done():
        _worker_task = asyncio.create_task(_consume())


async def enqueue_send(bot: Bot, event: Event, message: object) -> None:
    """把一条消息放入发送队列；队列满时等待（背压）。"""
    queue = _get_queue()
    _ensure_worker()

    if queue.qsize() >= int(MAX_PENDING * 0.8):
        logger.warning(
            "发送队列积压 {} 条，接近上限 {}，发送速度可能跟不上",
            queue.qsize(),
            MAX_PENDING,
        )

    await queue.put((bot, event, message))


def pending_count() -> int:
    """当前排队中的消息数，供监控或指令查询。"""
    return _get_queue().qsize()


async def _consume() -> None:
    queue = _get_queue()
    while True:
        bot, event, message = await queue.get()
        try:
            await bot.send(event, message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 单条失败不能终止发送循环
            logger.exception("队列消息发送失败，已跳过：{}", exc)
        finally:
            queue.task_done()

        # 间隔放在发送完成之后：实际节奏 = QQ API 耗时 + wait_seconds，
        # 比固定间隔更保守，不会在 API 变慢时叠加突发。
        await asyncio.sleep(get_send_wait_seconds())
