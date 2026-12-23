"""维护时间窗与过期阈值计算。"""

from __future__ import annotations

from datetime import datetime, time, timedelta


def parse_hhmm(value: str) -> time:
    try:
        hour_text, minute_text = str(value).strip().split(":", 1)
        hour, minute = int(hour_text), int(minute_text)
        return time(hour=hour, minute=minute)
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"时间格式必须为 HH:MM：{value!r}") from exc


def in_time_window(now: datetime, start: str, end: str) -> bool:
    """判断当前时间是否在维护窗内；支持跨天，如 23:30-01:00。"""
    start_time = parse_hhmm(start)
    end_time = parse_hhmm(end)
    current = now.time().replace(microsecond=0)

    if start_time == end_time:
        # 起止相同不视为覆盖全天，避免配置错误导致 24 小时拦截。
        return False

    if start_time < end_time:
        return start_time <= current < end_time

    return current >= start_time or current < end_time


def is_maintenance_active(
    now: datetime | None,
    enabled: bool,
    start: str,
    end: str,
) -> bool:
    if not enabled:
        return False
    try:
        return in_time_window(now or datetime.now(), start, end)
    except ValueError:
        # 非法时间配置不能让每条消息都抛异常；维护窗按“未开启”处理。
        return False


def audit_cutoff(now: datetime, retention_days: int) -> str:
    return (now - timedelta(days=retention_days)).isoformat(
        timespec="milliseconds"
    )
