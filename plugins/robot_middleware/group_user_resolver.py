"""群成员目标定位（OneBot IO 层）：@ / 群名片 / 昵称 / 角色卡名 -> owner_hash。

从 state_manager 抽出供背包等插件复用，行为与原实现一致：

- ``owner_hash_of``：QQ 号到库内 owner_hash（MD5）；
- ``extract_at_and_text``：取消息中第一个 @（@全体忽略）并拼接纯文本；
- ``resolve_text_user``：管理员纯文本指定他人时，先匹配群名片/昵称，
  再按角色卡名反查 owner_hash；多人命中或找不到时抛 StateTargetError。
"""

import hashlib

from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent

from common.db.card_repo import list_cards
from common.scope import current_group_id, data_group_id
from plugins.robot_middleware.state_target_parser import StateTargetError


def owner_hash_of(user_id: int) -> str:
    return hashlib.md5(str(user_id).encode("utf-8")).hexdigest()


def extract_at_and_text(message: Message) -> tuple[int | None, str]:
    """提取第一个 @ 的 qq（@全体成员忽略），并拼接全部文本段。"""
    at_qq: int | None = None
    text_parts: list[str] = []
    for seg in message:
        if seg.type == "at":
            qq = str(seg.data.get("qq", ""))
            if qq.isdigit() and at_qq is None:
                at_qq = int(qq)
        elif seg.type == "text":
            text_parts.append(seg.data.get("text", ""))
    return at_qq, "".join(text_parts)


async def resolve_text_user(
    bot: Bot, event: MessageEvent, text: str
) -> str:
    """群名片/昵称优先，其次角色卡名；返回目标 owner_hash。"""
    target = text.strip()

    source_group_id = current_group_id(event)
    db_group_id = data_group_id(event)
    members = await bot.get_group_member_list(group_id=source_group_id)
    matched = [
        m for m in members
        if (m.get("card") or "").strip() == target
        or (m.get("nickname") or "").strip() == target
    ]
    if len(matched) == 1:
        return owner_hash_of(matched[0]["user_id"])
    if len(matched) > 1:
        raise StateTargetError(
            f"群内有多个“{target}”，请直接用 @ 指定目标"
        )

    cards = await list_cards(db_group_id, None)
    card = next((c for c in cards if c["name"] == target), None)
    if card:
        return card["owner_hash"]

    raise StateTargetError(f"未找到群成员或角色卡“{target}”，建议直接 @ 对方")
