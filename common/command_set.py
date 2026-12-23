import json
from functools import lru_cache

from common.config import PROJECT_ROOT

COMMAND_SET_DIR = PROJECT_ROOT / "config" / "robot_command_set"
COMMON_SET_FILE = "common.json"


def _load_command_set(
    path,
) -> tuple[frozenset[str], dict[str, str], frozenset[str]]:
    """读取并校验单个命令集文件，返回 (命令集合, 用法映射, 私聊普通用户白名单)。"""
    if not path.exists():
        raise FileNotFoundError(f"命令集文件不存在：{path.name}")

    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)

    commands = data.get("commands", [])
    if not isinstance(commands, list) or not all(
        isinstance(item, str) for item in commands
    ):
        raise ValueError(f"{path.name} 的 commands 必须为字符串列表")

    usage = data.get("usage", {})
    if not isinstance(usage, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in usage.items()
    ):
        raise ValueError(
            f"{path.name} 的 usage 必须为字符串到字符串的映射"
        )

    # 用法条目只能引用已声明的命令，防止配置写错命令名
    unknown = set(usage) - set(commands)
    if unknown:
        raise ValueError(
            f"{path.name} 的 usage 含未声明命令：{'、'.join(sorted(unknown))}"
        )

    # 私聊白名单：普通成员可用的子集；缺省为空（公共命令集不需要）
    private_commands = data.get("private_user_commands", [])
    if not isinstance(private_commands, list) or not all(
        isinstance(item, str) for item in private_commands
    ):
        raise ValueError(f"{path.name} 的 private_user_commands 必须为字符串列表")
    unknown_private = set(private_commands) - set(commands)
    if unknown_private:
        raise ValueError(
            f"{path.name} 的 private_user_commands 含未声明命令："
            f"{'、'.join(sorted(unknown_private))}"
        )

    return frozenset(commands), dict(usage), frozenset(private_commands)


@lru_cache(maxsize=None)
def _load_cached(
    file_name: str,
) -> tuple[frozenset[str], frozenset[tuple[str, str]], frozenset[str]]:
    commands, usage, private_commands = _load_command_set(
        COMMAND_SET_DIR / file_name
    )
    return commands, frozenset(usage.items()), private_commands


def get_common_commands() -> frozenset[str]:
    """公共命令：与文游类型无关，任何群（含私聊）始终放行。"""
    return _load_cached(COMMON_SET_FILE)[0]


def get_common_usage() -> dict[str, str]:
    """返回公共命令的用法说明（命令名 -> 一行用法）。"""
    return dict(_load_cached(COMMON_SET_FILE)[1])


def is_common_command(command_name: str) -> bool:
    return command_name in get_common_commands()


def get_type_commands(game_type: str) -> frozenset[str]:
    """读取指定文游类型的命令集，结果缓存。"""
    return _load_cached(f"{game_type}.json")[0]


def get_type_usage(game_type: str) -> dict[str, str]:
    """返回指定文游类型命令的用法说明（命令名 -> 一行用法）。"""
    return dict(_load_cached(f"{game_type}.json")[1])


def get_private_user_commands(game_type: str) -> frozenset[str]:
    """普通成员在私聊可用的命令子集；管理员在私聊按整份命令集放行。"""
    return _load_cached(f"{game_type}.json")[2]


def is_private_user_command(command_name: str, game_type: str) -> bool:
    return command_name in get_private_user_commands(game_type)
