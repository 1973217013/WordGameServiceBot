"""操作审计的请求上下文与写入（粗粒度，不做字段级明细）。

记录字段（与 ``audit_log`` 表对应）：

- ``action``：操作名（命令名；两段式确认等非命令消息退化为消息首行）；
- ``user_id``：实际发令人的明文 QQ（管理员代操作记管理员，而非目标玩家）；
- ``group_id``：**消息来源群**；私聊为 ``-1``。注意它与数据库路由键不同：
  后续父子群可能把一个子群路由到父群的库，此时审计行仍记录真实来源子群；
- ``detail``：原始消息全文；
- ``created_at``：毫秒精度本地时间（ISO 文本，定长可按字典序比较，供定时清理）。

整体链路：

1. 入站中间件 ``plugins.robot_middleware.audit_context`` 为当前消息设置
   :class:`AuditContext`；
2. ``common.db.manager.group_connection`` 在业务事务**成功提交且确有写变更**后，
   用独立旁路连接写一行 ``audit_log``；
3. 被守卫拦截、参数/权限校验失败、事务回滚、只读查询都不会产生记录。

本模块不依赖 NoneBot，便于离线单测。
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime

# 仅约束“操作名/首行动作”长度；原始消息 detail 按原文完整保存（QQ 单条消息本身有上限）。
ACTION_LIMIT = 50
PRIVATE_GROUP_ID = -1
FALLBACK_ACTION = "消息操作"


@dataclass(frozen=True)
class AuditContext:
    group_id: int  # 消息来源群；私聊 -1（不是数据库路由键）
    user_id: int
    action: str  # 命令名；非命令消息取首行文本
    detail: str  # 原始消息全文


_ctx: ContextVar[AuditContext | None] = ContextVar("audit_context", default=None)


def set_context(ctx: AuditContext):
    return _ctx.set(ctx)


def get_context() -> AuditContext | None:
    return _ctx.get()


def reset_context(token) -> None:
    _ctx.reset(token)


def truncate(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def normalize_group_id(group_id: int | None) -> int:
    """群消息为真实群号；私聊（无 group_id）统一记 -1。"""
    if group_id is None:
        return PRIVATE_GROUP_ID
    return int(group_id)


def derive_action(command: str | None, text: str) -> str:
    """命令消息用命令名；否则取消息首个非空行（如“确认”），再兜底。"""
    if command and command.strip():
        return truncate(command.strip(), ACTION_LIMIT)

    raw = (text or "").strip()
    first_line = raw.splitlines()[0].strip() if raw else ""
    return truncate(first_line or FALLBACK_ACTION, ACTION_LIMIT)


def build_context(
    user_id: int,
    group_id: int | None,
    command: str | None,
    text: str,
) -> AuditContext:
    text = text or ""
    return AuditContext(
        group_id=normalize_group_id(group_id),
        user_id=int(user_id),
        action=derive_action(command, text),
        detail=text,
    )


def now_str() -> str:
    # 毫秒精度；同一格式定长，字符串比较即时间先后，可直接用于过期清理阈值。
    return datetime.now().isoformat(timespec="milliseconds")


def insert_audit(conn, ctx: AuditContext, created_at: str | None = None) -> None:
    """在给定连接上插入审计行（是否提交由调用方决定）。"""
    conn.execute(
        "INSERT INTO audit_log "
        "(group_id, user_id, action, detail, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            ctx.group_id,
            ctx.user_id,
            ctx.action,
            ctx.detail,
            created_at or now_str(),
        ),
    )
