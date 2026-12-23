"""修改角色卡的目标解析：把命令地址解析为 (角色卡名, 字段路径)。

地址约定：
- 含 ``>>``：左侧为显式指定的角色卡名，右侧为字段路径，如
  ``张三>>属性>力量相关：>攻击：``；
- 不含 ``>>``：省略卡名，整条地址即字段路径，默认修改当前用户自己的卡。

纯函数、不依赖 NoneBot 运行时，可直接单测。
"""


class UpdateTargetError(Exception):
    """修改目标解析错误，消息可直接回复用户。"""


def resolve_update_target(
    all_cards: list[dict],
    my_hash: str,
    manager: bool,
    addr: str,
) -> tuple[str, str]:
    """解析修改目标，返回 (角色卡名, 字段路径)。"""
    card_owner = {c["name"]: c["owner_hash"] for c in all_cards}

    if ">>" in addr:
        card_name, _, field_path = addr.partition(">>")
        card_name = card_name.strip()
        field_path = field_path.strip()

        if card_name not in card_owner:
            raise UpdateTargetError(f"未找到角色卡“{card_name}”")
        if card_owner[card_name] != my_hash and not manager:
            raise UpdateTargetError("你没有权限修改他人的角色卡")
        if not field_path:
            raise UpdateTargetError("请在 >> 后继续给出字段路径")
        return card_name, field_path

    # 省略卡名：默认修改自己的卡
    my_card = next(
        (c["name"] for c in all_cards if c["owner_hash"] == my_hash), None
    )
    if my_card is None:
        raise UpdateTargetError(
            "你在本群还没有角色卡；如需指定卡请用 卡名>>字段路径"
        )
    return my_card, addr.strip()
