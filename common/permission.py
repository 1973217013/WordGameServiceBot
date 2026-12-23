from nonebot import get_driver
from nonebot.adapters.onebot.v11 import Bot, MessageEvent, PrivateMessageEvent

from common.binding import get_card
from common.group_roles import effective_group_role
from common.scope import current_group_id


def _superuser_ids() -> set[int]:
    """读取 NoneBot 超级用户集合（``.env`` 的 ``SUPERUSERS``）。

    driver 尚未初始化（如脱离 NoneBot 的单元测试）时返回空集合，不抛异常。
    """
    try:
        raw = get_driver().config.superusers
    except Exception:
        return set()

    ids: set[int] = set()
    for value in raw or ():
        try:
            ids.add(int(value))
        except (TypeError, ValueError):
            continue
    return ids


def is_superuser(user_id: int) -> bool:
    try:
        return int(user_id) in _superuser_ids()
    except (TypeError, ValueError):
        return False


async def get_role(bot: Bot, event: MessageEvent) -> str:
    # 开发账号不依赖其在群内的真实身份，统一按群主处理，
    # 从而通过 is_manager 以及 /文游初始化 的 owner 校验。
    if is_superuser(event.user_id):
        return "owner"

    # 私聊：身份取绑定来源群里上次校验 / 刷新出来的角色快照；
    # private_scope 刷新时已合并父群管理员身份。
    if isinstance(event, PrivateMessageEvent):
        card = await get_card(event.user_id)
        if card is None:
            return ""
        return "admin" if card.is_admin else "member"

    source_group_id = current_group_id(event) or event.group_id
    sender_role = getattr(getattr(event, "sender", None), "role", None)
    return await effective_group_role(
        bot,
        source_group_id,
        event.user_id,
        source_role=sender_role,
    )


def is_manager(role: str) -> bool:
    return role in ("owner", "admin")


__all__ = ["get_role", "is_manager", "is_superuser"]
