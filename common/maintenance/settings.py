"""上线前维护策略：独立读取 ``config/maintenance.json``。

定时清理、群生命周期、凌晨维护守卫共用同一份配置；配置缺失或字段非法时
回落到代码内保守默认值，避免配置文件损坏导致机器人无法启动。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from common.config import PROJECT_ROOT

SETTINGS_PATH = PROJECT_ROOT / "config" / "maintenance.json"

DEFAULT_READONLY_COMMANDS = (
    "help",
    "使用手册",
    "ping",
    "当前群",
    "rd",
    "r",
    "w",
    "ww",
    "www",
    "ra",
    "查看角色卡",
    "玩家列表",
    "查看角色卡模板",
    "查看状态表",
    "查看状态表模板",
    "查看物品",
    "查看物品集",
    "查看背包",
    "查看战斗图",
    "战斗图列表",
    "距离",
    "查看卡片",
    "查看集合",
)

DEFAULT_CONFIRM_WORDS = ("确认", "取消")

DEFAULT_MESSAGES = {
    "superuser_blocked": "🌙 维护时段（{start}-{end}）仅允许查询命令，写操作与导出暂不可用",
    "inactive_warning": "⚠️ 本群已超过 {warn_days} 天未响应命令；若 {delete_days} 天内仍无命令，将删除数据并退群。",
}

DEFAULTS = {
    "enabled": True,
    "timezone": "Asia/Shanghai",
    "maintenance_window": {"start": "05:00", "end": "06:00"},
    "cleanup_time": "05:30",
    "audit_retention_days": 30,
    "binding_inactive_days": 30,
    "group_warn_days": 23,
    "group_delete_days": 30,
    "export_residue_retention_hours": 24,
    "export_wait_timeout_seconds": 300,
    "activity_throttle_seconds": 600,
    "auto_leave_uninitialized": True,
    "cleanup_orphan_sidecars": True,
    # 保护群只在本地 config/maintenance.json 里配置，仓库内不写真实群号；
    # 配置缺失时按"无保护群"运行，不会因为默认值写死而误伤别人的群。
    "protected_groups": [],
    "confirm_words": list(DEFAULT_CONFIRM_WORDS),
    "readonly_commands": list(DEFAULT_READONLY_COMMANDS),
    "messages": dict(DEFAULT_MESSAGES),
}


@dataclass(frozen=True)
class MaintenanceSettings:
    enabled: bool
    timezone: str
    start: str
    end: str
    cleanup_time: str
    audit_retention_days: int
    binding_inactive_days: int
    group_warn_days: int
    group_delete_days: int
    export_retention_hours: int
    export_wait_timeout_seconds: int
    activity_throttle_seconds: int
    auto_leave_uninitialized: bool
    cleanup_orphan_sidecars: bool
    protected_groups: frozenset[int]
    confirm_words: tuple[str, ...]
    readonly_commands: frozenset[str]
    messages: dict[str, str]

    def blocked_message(self) -> str:
        template = self.messages.get(
            "superuser_blocked", DEFAULT_MESSAGES["superuser_blocked"]
        )
        return template.format(start=self.start, end=self.end)

    def inactive_warning_message(self) -> str:
        template = self.messages.get(
            "inactive_warning", DEFAULT_MESSAGES["inactive_warning"]
        )
        return template.format(
            warn_days=self.group_warn_days,
            delete_days=self.group_delete_days,
        )


def _positive_int(value, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def _string_list(value, default: tuple[str, ...]) -> tuple[str, ...]:
    if not isinstance(value, list):
        return default
    result = tuple(str(item).strip() for item in value if str(item).strip())
    return result or default


def _group_ids(value) -> frozenset[int]:
    if not isinstance(value, list):
        return frozenset(DEFAULTS["protected_groups"])
    ids: set[int] = set()
    for item in value:
        try:
            ids.add(int(item))
        except (TypeError, ValueError):
            continue
    return frozenset(ids)


def load_settings(path: Path | str | None = None) -> MaintenanceSettings:
    config_path = Path(path) if path else SETTINGS_PATH
    raw: dict = {}
    if config_path.exists():
        try:
            with config_path.open("r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                raw = loaded
        except (OSError, json.JSONDecodeError):
            # 配置损坏时使用默认值；定时任务不能因配置文件错误而静默消失。
            raw = {}

    window = raw.get("maintenance_window")
    if not isinstance(window, dict):
        window = {}
    messages = raw.get("messages")
    if not isinstance(messages, dict):
        messages = {}

    return MaintenanceSettings(
        enabled=bool(raw.get("enabled", DEFAULTS["enabled"])),
        timezone=str(raw.get("timezone", DEFAULTS["timezone"])),
        start=str(window.get("start", DEFAULTS["maintenance_window"]["start"])),
        end=str(window.get("end", DEFAULTS["maintenance_window"]["end"])),
        cleanup_time=str(raw.get("cleanup_time", DEFAULTS["cleanup_time"])),
        audit_retention_days=_positive_int(
            raw.get("audit_retention_days"), DEFAULTS["audit_retention_days"]
        ),
        binding_inactive_days=_positive_int(
            raw.get("binding_inactive_days"), DEFAULTS["binding_inactive_days"]
        ),
        group_warn_days=_positive_int(
            raw.get("group_warn_days"), DEFAULTS["group_warn_days"]
        ),
        group_delete_days=_positive_int(
            raw.get("group_delete_days"), DEFAULTS["group_delete_days"]
        ),
        export_retention_hours=_positive_int(
            raw.get("export_residue_retention_hours"),
            DEFAULTS["export_residue_retention_hours"],
        ),
        export_wait_timeout_seconds=_positive_int(
            raw.get("export_wait_timeout_seconds"),
            DEFAULTS["export_wait_timeout_seconds"],
        ),
        activity_throttle_seconds=_positive_int(
            raw.get("activity_throttle_seconds"),
            DEFAULTS["activity_throttle_seconds"],
        ),
        auto_leave_uninitialized=bool(
            raw.get(
                "auto_leave_uninitialized",
                DEFAULTS["auto_leave_uninitialized"],
            )
        ),
        cleanup_orphan_sidecars=bool(
            raw.get(
                "cleanup_orphan_sidecars",
                DEFAULTS["cleanup_orphan_sidecars"],
            )
        ),
        protected_groups=_group_ids(raw.get("protected_groups")),
        confirm_words=_string_list(
            raw.get("confirm_words"), DEFAULT_CONFIRM_WORDS
        ),
        readonly_commands=frozenset(
            _string_list(raw.get("readonly_commands"), DEFAULT_READONLY_COMMANDS)
        ),
        messages={**DEFAULT_MESSAGES, **{str(k): str(v) for k, v in messages.items()}},
    )


@lru_cache(maxsize=1)
def get_maintenance_settings() -> MaintenanceSettings:
    return load_settings()


def reload_settings() -> MaintenanceSettings:
    get_maintenance_settings.cache_clear()
    return get_maintenance_settings()
