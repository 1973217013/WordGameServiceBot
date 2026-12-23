"""背包命令参数解析（纯函数，不访问数据库）。

数量语法统一为 ``物品名*n``（兼容全角 ``＊``），省略数量时为 1：

- 添加 / 丢弃：``血瓶*3<<蓝瓶<<钥匙*1``（``<<`` 分隔批量）；
- 使用：``血瓶*2,蓝瓶``（逗号分隔批量，中英文逗号均可）；
- 查看他人：``用户段>>`` 或 ``@某人``（@ 由消息段提取），背包没有
  表名/字段层，``>>`` 后的内容一律忽略。

背包允许出现未在物品模板中预定义的名字，因此这里只校验非空与数量，
不校验物品是否存在。
"""

import re
from dataclasses import dataclass

MAX_QTY = 9999

_QTY_SUFFIX = re.compile(r"^(.*?)[*＊]\s*(\d+)\s*$")


class BagParseError(ValueError):
    """背包参数错误，消息可直接回复用户。"""


@dataclass(frozen=True)
class BagEntry:
    name: str
    qty: int = 1


def parse_entry(token: str) -> BagEntry:
    """解析单个 ``名字*n``；无数量后缀时 qty=1。"""
    text = (token or "").strip()
    if not text:
        raise BagParseError("物品名不能为空")

    match = _QTY_SUFFIX.match(text)
    if not match:
        return BagEntry(text, 1)

    name = match.group(1).strip()
    if not name:
        raise BagParseError("物品名不能为空")
    qty = int(match.group(2))
    if qty <= 0:
        raise BagParseError(f"“{name}”的数量必须大于 0")
    if qty > MAX_QTY:
        raise BagParseError(f"单次数量不能超过 {MAX_QTY}")
    return BagEntry(name, qty)


def parse_caret_batch(text: str) -> list[BagEntry]:
    """解析 ``<<`` 分隔的添加/丢弃批量。"""
    entries: list[BagEntry] = []
    for chunk in (text or "").split("<<"):
        # 数量与名字在同一行；误带换行时只取首个非空行
        line = next((ln.strip() for ln in chunk.splitlines() if ln.strip()), "")
        if line:
            entries.append(parse_entry(line))
    if not entries:
        raise BagParseError("缺少物品，多个物品可用 << 分隔，如 血瓶*3<<蓝瓶")
    return entries


def parse_comma_batch(text: str) -> list[BagEntry]:
    """解析逗号分隔的使用批量。"""
    entries: list[BagEntry] = []
    for chunk in re.split(r"[,，]", text or ""):
        token = chunk.strip()
        if token:
            entries.append(parse_entry(token))
    if not entries:
        raise BagParseError("缺少要使用的物品，如 /使用物品 血瓶*2,蓝瓶")
    return entries


def view_user_segment(text: str) -> str | None:
    """查看命令中提取管理员指定的用户段。

    查看命令没有物品参数，因此无论是否含 ``>>``，第一段（无 ``>>`` 时即
    整段文本）都视为目标用户；``>>`` 后的内容忽略。纯空白返回 None。

    注意与 :func:`split_target_prefix` 区分：添加/给予等写命令在没有 ``>>``
    时整段是物品列表而不是用户名。
    """
    t = (text or "").strip()
    if not t:
        return None
    first = t.split(">>", 1)[0]
    first = first.strip().strip(">").strip()
    return first or None


def split_target_prefix(text: str) -> tuple[str | None, str]:
    """拆分背包命令开头的 ``用户段>>物品参数``。

    背包没有表名/字段层，物品参数本身只用 ``,`` / ``<<`` / ``*n``，
    因此第一个 ``>>`` 固定视为“目标用户”分隔符。无有效前缀时返回
    ``(None, 原文)``，由调用方按本人处理。
    """
    t = (text or "").strip()
    if ">>" not in t:
        return None, t

    left, right = t.split(">>", 1)
    left = left.strip().strip(">").strip()
    right = right.strip()
    if not left:
        return None, t
    return left, right


_SET_COMMA_QTY = re.compile(r"^(.*?)[,，]\s*(\d+)\s*$")


def parse_set_entry(text: str) -> BagEntry:
    """解析 ``/设置背包物品`` 的单个物品与目标数量。

    兼容 ``物品,数量`` 与 ``物品*数量``；与添加/丢弃不同，数量允许为 ``0``，
    表示直接清除该物品。设置是覆盖数量而非累加，因此不支持 ``<<`` 批量。
    """
    t = (text or "").strip()
    if not t:
        raise BagParseError("缺少物品与数量，如 血瓶,5（数量 0 表示清除）")

    name: str | None = None
    qty: int | None = None

    star = _QTY_SUFFIX.match(t)
    if star:
        name = star.group(1).strip()
        qty = int(star.group(2))
    else:
        comma = _SET_COMMA_QTY.match(t)
        if comma:
            name = comma.group(1).strip()
            qty = int(comma.group(2))

    if name is None or qty is None:
        raise BagParseError(
            "请指定数量，如 血瓶,5 或 血瓶*5；数量 0 表示清除该物品"
        )
    if not name:
        raise BagParseError("物品名不能为空")
    if qty > MAX_QTY:
        raise BagParseError(f"单次设置数量不能超过 {MAX_QTY}")
    return BagEntry(name, qty)
