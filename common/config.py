import json
from functools import lru_cache
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = PROJECT_ROOT / "config" / "robot_config.json"

DEFAULT_CONFIG = {
    "send_wait_time": 500,
    "supported_game_types": ["rpg"],
}


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        return dict(DEFAULT_CONFIG)
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        data = json.load(f)
    config = dict(DEFAULT_CONFIG)
    config.update(data)
    return config


@lru_cache(maxsize=1)
def get_config() -> dict:
    return load_config()


def reload_config() -> dict:
    get_config.cache_clear()
    return get_config()


def get_send_wait_seconds() -> float:
    raw = get_config().get("send_wait_time", 3000)
    if not isinstance(raw, (int, float)) or isinstance(raw, bool) or raw < 0:
        raise ValueError("send_wait_time 必须为非负数字，单位毫秒")
    return raw / 1000.0


def get_supported_game_types() -> list[str]:
    types = get_config().get("supported_game_types", [])
    if not isinstance(types, list) or not all(isinstance(t, str) for t in types):
        raise ValueError("supported_game_types 必须为字符串列表")
    return types
