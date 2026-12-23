"""物品集命令参数解析（纯函数，不访问数据库）。

两类语法：

- 集合物品维护：``集名>>物品1<<物品2``（``>>`` 分隔集合与物品列表，
  ``<<`` 分隔多个物品，``>`` 两侧空格宽松）。
- 随机抽取：``集名,数量,是否重复``（中英文逗号均可，数量与重复标志可省略，
  默认抽 1 个、不重复）。
"""

import re
from dataclasses import dataclass

# 有放回 / 允许重复的取值
_REPEAT_TRUE = {
    "是", "可重复", "重复", "允许重复", "有放回", "true", "1", "y", "yes",
}
# 无放回 / 不允许重复的取值
_REPEAT_FALSE = {
    "否", "不重复", "不可重复", "不允许重复", "无放回", "false", "0", "n", "no",
}

# 单次抽取数量保护上限（有放回时数量不受池大小约束，避免误填超大数）
MAX_DRAW_COUNT = 1000


class ItemSetParseError(ValueError):
    """参数解析错误，消息可直接回复用户。"""


@dataclass(frozen=True)
class DrawRequest:
    set_name: str
    count: int
    replace: bool


def parse_set_items(text: str) -> tuple[str, list[str]]:
    """解析 ``集名>>物品1<<物品2``，返回 (集名, 物品名列表)。"""
    compact = re.sub(r"\s*>\s*", ">", (text or "").strip())
    if ">>" not in compact:
        raise ItemSetParseError("请用 集名>>物品 指定集合与物品，多个物品用 << 分隔")

    set_name, _, rest = compact.partition(">>")
    set_name = set_name.strip()
    items = [part.strip() for part in rest.split("<<") if part.strip()]

    if not set_name:
        raise ItemSetParseError("缺少物品集名称")
    if not items:
        raise ItemSetParseError("缺少物品名称，多个物品用 << 分隔")
    return set_name, items


def parse_draw_args(text: str) -> DrawRequest:
    """解析 ``集名[,数量[,是否重复]]``；数量默认 1，重复默认 False（不重复）。"""
    parts = [part.strip() for part in re.split(r"[,，]", (text or "").strip())]
    if not parts or not parts[0]:
        raise ItemSetParseError("格式：/抽取物品 物品集,数量,是否重复")

    set_name = parts[0]
    count = 1
    replace = False

    if len(parts) > 3:
        raise ItemSetParseError("参数过多，格式：/抽取物品 物品集,数量,是否重复")

    if len(parts) >= 2 and parts[1]:
        token = parts[1]
        if not token.isdigit():
            raise ItemSetParseError(f"抽取数量必须是正整数，收到“{token}”")
        count = int(token)
        if count <= 0:
            raise ItemSetParseError("抽取数量必须大于 0")
        if count > MAX_DRAW_COUNT:
            raise ItemSetParseError(f"单次最多抽取 {MAX_DRAW_COUNT} 个")

    if len(parts) == 3 and parts[2]:
        flag = parts[2].lower()
        if flag in _REPEAT_TRUE:
            replace = True
        elif flag in _REPEAT_FALSE:
            replace = False
        else:
            raise ItemSetParseError(
                "“是否重复”请填 可重复/不重复（或 是/否、true/false）"
            )

    return DrawRequest(set_name=set_name, count=count, replace=replace)
