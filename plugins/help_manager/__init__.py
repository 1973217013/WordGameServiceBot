"""/help 公共命令：逐级浏览指令帮助树 ``config/robot_command_set/help.json``。

无需文游初始化，群聊 / 私聊均可用：命令已注册进 ``common.json``，
``init_guard`` 对公共命令直接放行。帮助树随项目部署，路径相对项目根。
"""

import json
from functools import lru_cache

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent
from nonebot.params import CommandArg

from common import safe_send
from common.config import PROJECT_ROOT
from plugins.robot_middleware.help_parser import HelpPathError, render_help

HELP_FILE = PROJECT_ROOT / "config" / "robot_command_set" / "help.json"


@lru_cache(maxsize=1)
def load_help_tree() -> dict:
    """读取并缓存帮助树；修改 help.json 后需重启生效（与命令集缓存一致）。"""
    with HELP_FILE.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not data:
        raise ValueError("help.json 根必须是非空对象")
    return data


help_cmd = on_command("help", priority=5, block=True)


@help_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    try:
        output = render_help(load_help_tree(), args.extract_plain_text())
    except HelpPathError as e:
        await safe_send(bot, event, f"❌ {e}")
        return
    except (OSError, json.JSONDecodeError, ValueError) as e:
        await safe_send(bot, event, f"❌ 帮助数据加载失败：{e}")
        return

    await safe_send(bot, event, output)
