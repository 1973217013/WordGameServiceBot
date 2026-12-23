"""导出任务队列与合成线程池。

触发命令只负责校验并入队，不阻塞消息处理：

- 一个 :class:`asyncio.Queue` 承载等待中的导出任务；
- ``concurrency`` 个 worker 协程（默认 5）消费队列，合成是阻塞型 IO/CPU
  操作（查库、写 CSV、备份、压缩），通过独立 ``ThreadPoolExecutor`` 执行；
- 合成完成后仍占用该 worker，直到文件上传 API 返回（“确认发送完成”）才
  清理临时文件并释放槽位；
- 同一群同时只允许一个导出任务（排队或合成中），避免连点打爆磁盘与数据库。

队列只在内存：进程重启后未完成任务丢失，但限频时间以数据库为准，
已成功导出的群当天仍受限。
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

from nonebot import logger

from common import safe_send, send_local_file
from common.audit import AuditContext, reset_context, set_context
from common.db.export_repo import mark_exported
from .builder import build_archive, discard_archive


class ExportAlreadyRunning(Exception):
    """该群已有导出任务在排队或合成中。"""


@dataclass
class ExportJob:
    group_id: int
    group_name: str
    user_id: int
    bot: Any
    event: Any
    is_superuser: bool = False
    # 入队时的审计上下文；限频时间在发送成功后才落库，需透传到 worker，
    # 让这次 UPDATE 同样触发 audit_log（私聊来源 group_id=-1）。
    audit_context: AuditContext | None = None


BuildFn = Callable[[int, str | None], Path]
SendFn = Callable[..., Awaitable[bool]]
MarkFn = Callable[[int], Awaitable[None]]


class ExportManager:
    def __init__(
        self,
        concurrency: int = 5,
        build_fn: BuildFn | None = None,
        send_fn: SendFn | None = None,
        mark_fn: MarkFn | None = None,
    ) -> None:
        self._concurrency = concurrency
        self._build_fn = build_fn or build_archive
        self._send_fn = send_fn or send_local_file
        self._mark_fn = mark_fn or mark_exported

        self._queue: asyncio.Queue[ExportJob] | None = None
        self._workers: list[asyncio.Task] = []
        self._pool = ThreadPoolExecutor(
            max_workers=concurrency, thread_name_prefix="csv-export"
        )
        # 排队中 + 合成/发送中的群，进程内去重。
        self._active_groups: set[int] = set()

    def _ensure_started(self) -> None:
        if self._queue is not None:
            return
        self._queue = asyncio.Queue()
        for i in range(self._concurrency):
            self._workers.append(
                asyncio.create_task(self._worker(i), name=f"export-worker-{i}")
            )

    def is_active(self, group_id: int) -> bool:
        return group_id in self._active_groups

    def queue_size(self) -> int:
        return self._queue.qsize() if self._queue is not None else 0

    async def wait_idle(self, timeout: float | None = None) -> bool:
        """等待队列中的任务全部完成并发送收尾；超时返回 False。

        定时清理导出残留前必须调用：``task_done`` 发生在临时目录删除之后，
        因此正常返回时不会再有 worker 读写导出目录。
        """
        if self._queue is None:
            return True
        try:
            await asyncio.wait_for(self._queue.join(), timeout=timeout)
        except asyncio.TimeoutError:
            return False
        return not self._active_groups

    async def enqueue(self, job: ExportJob) -> int:
        """入队并返回前方排队任务数；同群已有任务时抛 :class:`ExportAlreadyRunning`。"""
        self._ensure_started()
        if job.group_id in self._active_groups:
            raise ExportAlreadyRunning(job.group_id)
        self._active_groups.add(job.group_id)
        await self._queue.put(job)
        return self._queue.qsize()

    async def _notify(self, job: ExportJob, text: str) -> None:
        try:
            await safe_send(job.bot, job.event, text)
        except Exception:  # noqa: BLE001 - 通知失败不影响清理主流程
            logger.exception("导出结果通知发送失败 group={}", job.group_id)

    async def _worker(self, index: int) -> None:
        assert self._queue is not None
        while True:
            job = await self._queue.get()
            zip_path: Path | None = None
            try:
                loop = asyncio.get_running_loop()
                logger.info(
                    "开始合成导出文件 group={} user={} worker={}",
                    job.group_id,
                    job.user_id,
                    index,
                )
                zip_path = await loop.run_in_executor(
                    self._pool,
                    self._build_fn,
                    job.group_id,
                    job.group_name,
                )

                uploaded = await self._send_fn(
                    job.bot, job.event, zip_path, zip_path.name
                )
                if not uploaded:
                    await self._notify(job, "❌ 文件发送失败，请重试")
                    continue

                # 仅在文件确认发送成功后落限频时间；超管调试导出不占群配额。
                if not job.is_superuser:
                    token = None
                    if job.audit_context is not None:
                        token = set_context(job.audit_context)
                    try:
                        await self._mark_fn(job.group_id)
                    finally:
                        if token is not None:
                            reset_context(token)

                await self._notify(job, "✅ 数据导出完成")
                logger.success(
                    "导出完成并已发送 group={} user={}",
                    job.group_id,
                    job.user_id,
                )
            except Exception:  # noqa: BLE001 - 单任务失败不能拖垮 worker
                logger.exception(
                    "导出任务失败 group={} user={}",
                    job.group_id,
                    job.user_id,
                )
                await self._notify(job, "❌ 导出失败，请稍后重试")
            finally:
                if zip_path is not None:
                    discard_archive(zip_path)
                self._active_groups.discard(job.group_id)
                self._queue.task_done()

    def shutdown(self) -> None:
        for task in self._workers:
            task.cancel()
        self._workers.clear()
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._queue = None


# 插件共用的进程内单例。
export_manager = ExportManager()
