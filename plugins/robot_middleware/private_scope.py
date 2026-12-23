"""私聊数据域中间件：把“私聊命令”映射到用户绑定的群。

只处理私聊命令，且只做三件事：解析群卡、校验能不能用、注入
:class:`common.scope.DataScope`。具体命令的业务校验（目标、参数、所有者）
仍由各插件自己负责——私聊不改变命令本身的权限要求，只改变数据落在哪个群。

拦截顺序（前面的先判，命中即 IgnoredException）：

1. 公共命令（help / 使用手册 / 切换群 / 当前群 / 骰子）不干预；
2. 没有群卡 → 提示先 /切换群；
3. 绑定的群库不存在 → 清卡并提示未初始化；
4. 角色快照过期 → 回查群成员身份，查不到按无权限处理；
5. 建库/删库类高危命令 → 私聊禁用，回群内执行；
6. 命令不属于该文游类型 → 提示不支持；
7. 普通成员只能用白名单命令（管理员与超管全量放行）。
"""

from nonebot.adapters import Bot, Event
from nonebot.adapters.onebot.v11 import PrivateMessageEvent
from nonebot.exception import IgnoredException
from nonebot.message import run_preprocessor
from nonebot.params import Command

from common import binding, safe_send
from common.command_set import (
    get_private_user_commands,
    get_type_commands,
    is_common_command,
)
from common.db.manager import get_game_type, is_initialized
from common.group_relation import get_parent_id
from common.permission import is_superuser
from common.scope import DataScope, set_scope

# 建库/删库类命令：即使群主本人也不允许在私聊触发。
PRIVATE_BLOCKED_COMMANDS = frozenset({"文游初始化"})


@run_preprocessor
async def private_scope(
    bot: Bot,
    event: Event,
    cmd: tuple[str, ...] | None = Command(),
) -> None:
    if not isinstance(event, PrivateMessageEvent):
        return

    card = await binding.get_card(event.user_id)

    # 非命令消息（“确认/取消”等）：不判权限，只把数据域摆好，
    # 让各插件的二次确认监听器能在私聊里对上同一张表；无卡则不设上下文，
    # 监听器用 current_group_id 拿到 None 后会安静跳过。
    if cmd is None:
        if card is not None:
            parent_id = await get_parent_id(card.group_id)
            db_group_id = parent_id or card.group_id
            if is_initialized(db_group_id):
                set_scope(
                    DataScope(
                        group_id=card.group_id,
                        game_type=card.game_type,
                        is_admin=card.is_admin,
                    )
                )
        return

    command_name = cmd[0]

    # 建库/删库类命令虽然登记在公共指令集里，但私聊一律拒绝并给出明确提示，
    # 否则会被“公共命令放行”直接跳过，变成没有回应的静默。
    if command_name in PRIVATE_BLOCKED_COMMANDS:
        await safe_send(bot, event, "❌ 该命令涉及建库/删库，请在群内执行")
        raise IgnoredException("dangerous command in private chat")

    if is_common_command(command_name):
        return

    if card is None:
        await safe_send(bot, event, "❌ 请先 /切换群 <群号>")
        raise IgnoredException("private chat without group binding")

    parent_id = await get_parent_id(card.group_id)
    db_group_id = parent_id or card.group_id

    if not is_initialized(db_group_id):
        await binding.forget(event.user_id)
        if parent_id:
            message = f"❌ 绑定群的父群（{parent_id}）尚未初始化，已解除绑定"
        else:
            message = f"❌ 绑定的群（{card.group_id}）尚未初始化，已解除绑定"
        await safe_send(bot, event, message)
        raise IgnoredException("bound data group has no database")

    if binding.is_stale(card):
        refreshed = await binding.refresh_role(bot, card)
        if refreshed is None:
            await safe_send(
                bot,
                event,
                "❌ 无法校验群身份，请重新 /切换群 <群号>",
            )
            raise IgnoredException("cannot verify membership")
        card = refreshed

    try:
        game_type = await get_game_type(db_group_id)
    except (ValueError, FileNotFoundError):
        await safe_send(bot, event, "❌ 群数据异常，请重新 /切换群 <群号>")
        raise IgnoredException("bound group game type missing")

    if not game_type or command_name not in get_type_commands(game_type):
        await safe_send(
            bot,
            event,
            f"❌ 当前文游类型“{game_type or '未知'}”不支持该命令",
        )
        raise IgnoredException("command not in type set")

    privileged = is_superuser(event.user_id) or card.is_admin
    if not privileged and command_name not in get_private_user_commands(
        card.game_type
    ):
        await safe_send(bot, event, "❌ 需要群管理员身份")
        raise IgnoredException("command requires manager in private chat")

    set_scope(
        DataScope(
            group_id=card.group_id,
            game_type=game_type,
            is_admin=privileged,
        )
    )
    await binding.touch(card)
