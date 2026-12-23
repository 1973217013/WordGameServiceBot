from nonebot.adapters import Bot, Event
from nonebot.adapters.onebot.v11 import GroupMessageEvent
from nonebot.exception import IgnoredException
from nonebot.message import run_preprocessor
from nonebot.params import Command

from common import safe_send
from common.command_set import get_type_commands, is_common_command
from common.db.manager import get_game_type, is_initialized
from common.group_relation import get_parent_id
from common.scope import data_group_id, get_scope


@run_preprocessor
async def init_guard(
    bot: Bot,
    event: Event,
    cmd: tuple[str, ...] | None = Command(),
) -> None:
    """命令集实时推导守卫。

    - 非命令事件（on_message 监听器）不干预，交由其自身逻辑
    - 公共命令始终放行（含私聊）
    - 群聊：未初始化群拦截、不属于本群类型命令集拦截
    - 私聊：绑定、身份与命令集由 ``private_scope`` 前置完成，这里只兜底
      未绑定场景，避免漏网的私聊命令穿透到业务插件
    """
    if cmd is None:
        return

    command_name = cmd[0]

    if is_common_command(command_name):
        return

    if isinstance(event, GroupMessageEvent):
        source_group_id = event.group_id
        parent_id = await get_parent_id(source_group_id)
        db_group_id = data_group_id(event)

        if not is_initialized(db_group_id):
            if parent_id:
                message = "❌ 父群尚未初始化，请先在父群执行 /文游初始化"
            else:
                message = "❌ 本群尚未初始化文游，请先由群主执行 /文游初始化"
            await safe_send(bot, event, message)
            raise IgnoredException("group not initialized")

        game_type = await get_game_type(db_group_id)
        if command_name not in get_type_commands(game_type):
            await safe_send(
                bot, event, f"❌ 当前文游类型“{game_type}”不支持该命令"
            )
            raise IgnoredException("command not in type set")
        return

    if get_scope() is None:
        await safe_send(bot, event, "❌ 请先 /切换群 <群号>")
        raise IgnoredException("command unavailable in private chat")
