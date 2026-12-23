"""维护时段命令判定（不依赖 NoneBot，便于单测）。

口径：

- 普通用户：维护窗内对命令和“确认/取消”等写操作确认静默忽略；
- 超级管理员：仍收到拒绝提示，但只放行显式只读命令；
- 非命令闲聊不拦截，避免机器人对普通聊天产生无意义响应。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class GuardDecision:
    allowed: bool
    silent: bool = False
    message: str | None = None


def first_line(text: str | None) -> str:
    if not text:
        return ""
    return text.strip().splitlines()[0].strip()


def evaluate_request(
    *,
    maintenance_active: bool,
    is_superuser: bool,
    command_name: str | None,
    text: str | None,
    readonly_commands: frozenset[str] | set[str],
    confirm_words: tuple[str, ...] | list[str],
    blocked_message: str,
) -> GuardDecision:
    if not maintenance_active:
        return GuardDecision(allowed=True)

    confirm = first_line(text) in set(confirm_words)
    is_action = command_name is not None or confirm

    if not is_action:
        return GuardDecision(allowed=True)

    if not is_superuser:
        return GuardDecision(allowed=False, silent=True)

    if command_name is not None and command_name in readonly_commands:
        return GuardDecision(allowed=True)

    # 确认/取消可能触发删卡、清背包、删库等二段写操作，维护窗内同样拒绝。
    return GuardDecision(allowed=False, silent=False, message=blocked_message)
