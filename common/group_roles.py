"""OneBot 群角色查询与父子群管理员并集判定。

子群绑定父群后，管理权限取并集：

- 子群 owner/admin 可以在子群管理共享的父群数据；
- 父群 owner/admin 同样可以从子群发起管理操作；
- 超级账号在业务层统一按 owner 处理。

父群接口失败时按“不具备父群管理员身份”处理，不影响子群自身角色。
"""

from __future__ import annotations

from nonebot import get_driver
from nonebot.adapters.onebot.v11 import Bot

from common.group_relation import get_parent_id

MANAGER_ROLES = frozenset({"owner", "admin"})


def is_superuser(user_id: int) -> bool:
    try:
        raw = get_driver().config.superusers
    except Exception:  # noqa: BLE001 - 脱离 NoneBot 的离线单测
        return False

    try:
        return int(user_id) in {int(value) for value in raw or ()}
    except (TypeError, ValueError):
        return False


async def query_member_role(
    bot: Bot, group_id: int, user_id: int
) -> str:
    info = await bot.get_group_member_info(
        group_id=int(group_id), user_id=int(user_id), no_cache=True
    )
    return str(info.get("role") or "")


async def is_parent_manager(
    bot: Bot,
    source_group_id: int,
    user_id: int,
) -> bool:
    parent_id = await get_parent_id(source_group_id)
    if not parent_id or parent_id == int(source_group_id):
        return False

    try:
        role = await query_member_role(bot, parent_id, user_id)
    except Exception:  # noqa: BLE001 - 父群不可见/成员信息失败均不授予权限
        return False
    return role in MANAGER_ROLES


async def effective_group_role(
    bot: Bot,
    source_group_id: int,
    user_id: int,
    source_role: str | None = None,
) -> str:
    """返回来源群视角的有效角色；父群管理员在子群按 admin 处理。

    ``source_role`` 可直接传入事件 sender.role，避免重复请求子群成员接口。
    子群 owner 仍返回 ``owner``，绑定/解绑等“仅群主”命令不会被父群 admin 绕过。
    """
    if is_superuser(user_id):
        return "owner"

    role = source_role
    if not role:
        try:
            role = await query_member_role(bot, source_group_id, user_id)
        except Exception:  # noqa: BLE001
            role = ""

    if role == "owner":
        return "owner"
    if role in MANAGER_ROLES:
        return role

    if await is_parent_manager(bot, source_group_id, user_id):
        return "admin"

    return role or "member"
