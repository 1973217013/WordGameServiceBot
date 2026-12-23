"""通用本地文件发送中间件。

把运行机器上的文件通过 OneBot v11 的文件上传扩展 API 发到当前会话：

- 群聊走 ``upload_group_file``，私聊走 ``upload_private_file``
  （NapCat / go-cqhttp / Lagrange 等主流实现均支持，``file`` 传服务器绝对路径）。
- 入参路径推荐写相对项目根的相对路径（如 ``"指令使用手册.md"``），
  由 :data:`common.config.PROJECT_ROOT` 解析，部署到任意目录 / 操作系统都不绑定盘符。

与 :func:`common.sender.safe_send` 不同：群文件不是普通文本消息段，无法走
文本发送队列，因此这里直接调用上传 API；文件类指令频率通常很低（手册、
导出结果等），暂不接入限速队列。
"""

from pathlib import Path
from typing import Any

from nonebot import logger

from common.config import PROJECT_ROOT


def resolve_project_file(path: str | Path) -> Path:
    """把相对路径解析为相对项目根的路径；绝对路径原样包装返回。"""
    p = Path(path)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    return p


async def send_local_file(
    bot: Any,
    event: Any,
    path: str | Path,
    file_name: str | None = None,
) -> bool:
    """把本地文件上传到事件所在会话。

    成功返回 ``True``；文件不存在、无法识别会话目标或上传 API 异常时记录日志
    并返回 ``False``，由调用方决定如何提示用户。

    事件只需具备 ``group_id``（群聊）或 ``user_id``（私聊）属性，不依赖具体
    Event 类型，便于复用与离线测试。
    """
    file_path = resolve_project_file(path)
    if not file_path.is_file():
        logger.error("待发送文件不存在或不是普通文件：{}", file_path)
        return False

    name = file_name or file_path.name
    absolute_path = str(file_path.resolve())

    group_id = getattr(event, "group_id", None)
    user_id = getattr(event, "user_id", None)

    try:
        if group_id is not None:
            await bot.call_api(
                "upload_group_file",
                group_id=group_id,
                file=absolute_path,
                name=name,
            )
        elif user_id is not None:
            await bot.call_api(
                "upload_private_file",
                user_id=user_id,
                file=absolute_path,
                name=name,
            )
        else:
            logger.error("无法识别文件发送目标：事件缺少 group_id / user_id")
            return False
    except Exception as exc:  # noqa: BLE001 - 上传失败不应中断命令处理协程
        logger.exception("文件上传失败（{}）：{}", name, exc)
        return False

    logger.success("已发送文件：{}", name)
    return True
