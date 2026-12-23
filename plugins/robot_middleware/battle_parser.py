"""战斗图命令参数解析（纯函数，不访问数据库）。

当前图模型（B 方案）：除 ``/新建战斗图``、``/切换图``、``/查看战斗图 [图名]``、
``/战斗图列表`` 外，单位/标签/距离命令一律作用于群内当前激活图，因此本模块
不解析 ``图名>>`` 前缀。

语法约定（与背包/物品集保持一致）：

- 新建：``图名,宽*高``，如 ``主城,100*100``；
- 坐标点：``单位名,x,y``（中英文逗号均可），如 ``哥布林,12,8``；
- 标签条目：``单位名,标签``，同一单位的后续 ``<<`` 条目可省略单位名；
- 两点距离：``单位A,单位B``；
- 批量统一用 ``<<`` 分隔：批量单位名、批量标签条目、批量删图名。

名字类字段禁止出现命令分隔符（逗号 / ``*`` / ``<`` / ``>`` / 换行），
避免与尺寸、坐标、``>>`` 前缀及批量语法冲突。
"""

import math
import re
from dataclasses import dataclass

MAX_MAP_NAME_LEN = 20
MAX_TOKEN_NAME_LEN = 20
MAX_TAG_LEN = 12
MAX_BATCH_ITEMS = 100
MAX_MAP_DIM = 10000.0

_COMMA_SPLIT = re.compile(r"[,，]")
_DIM_SPLIT = re.compile(r"[*＊]")

# 名字中不允许出现的字符：逗号（字段分隔）、星号（尺寸/数量）、
# 尖括号（模板标记与 >> 前缀）、换行（一条命令单行）。
_FORBIDDEN_CHARS = ("<<", ">>", ",", "，", "*", "＊", "<", ">", "\n", "\r")


class BattleParseError(ValueError):
    """战斗图参数错误，消息可直接回复用户。"""


@dataclass(frozen=True)
class CreateMapSpec:
    name: str
    width: float
    height: float


@dataclass(frozen=True)
class PointSpec:
    name: str
    x: float
    y: float


@dataclass(frozen=True)
class TagEntry:
    token: str
    tag: str


def format_num(value: float) -> str:
    """坐标/距离展示：整数去掉 ``.0``，非整数保留最多两位小数。"""
    value = float(value)
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _clean_name(text: str, what: str, max_len: int) -> str:
    name = (text or "").strip()
    if not name:
        raise BattleParseError(f"{what}不能为空")
    for bad in _FORBIDDEN_CHARS:
        if bad in name:
            raise BattleParseError(
                f"{what}“{name}”不能包含逗号、星号、尖括号或换行等分隔字符"
            )
    if len(name) > max_len:
        raise BattleParseError(f"{what}最长 {max_len} 个字符")
    return name


def _parse_number(token: str, what: str) -> float:
    raw = (token or "").strip()
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise BattleParseError(f"{what}必须是数字，当前为“{raw}”") from None
    if not math.isfinite(value):
        raise BattleParseError(f"{what}必须是有限数字")
    return value


def _split_fields(text: str, expected: int, hint: str) -> list[str]:
    """按中英文逗号切分并要求恰好 expected 个非空字段（不预先 strip 校验）。"""
    parts = [p.strip() for p in _COMMA_SPLIT.split(text or "")]
    if len(parts) != expected or any(p == "" for p in parts):
        raise BattleParseError(hint)
    return parts


def parse_map_name(text: str) -> str:
    """切换/删除单图等场景的单个图名。"""
    return _clean_name(text, "战斗图名", MAX_MAP_NAME_LEN)


def parse_optional_map_name(text: str) -> str | None:
    """查看命令的可选图名：空白表示看当前激活图。"""
    t = (text or "").strip()
    if not t:
        return None
    return _clean_name(t, "战斗图名", MAX_MAP_NAME_LEN)


def parse_create_map(text: str) -> CreateMapSpec:
    """解析 ``图名,宽*高``。"""
    raw = (text or "").strip()
    if not raw:
        raise BattleParseError("格式：/新建战斗图 图名,宽*高，如 主城,100*100")
    if "\n" in raw or "\r" in raw:
        raise BattleParseError("新建战斗图参数需写在同一行：图名,宽*高")

    name_part, dim_part = _split_fields(
        raw, 2, "格式：/新建战斗图 图名,宽*高，如 主城,100*100"
    )
    name = _clean_name(name_part, "战斗图名", MAX_MAP_NAME_LEN)

    dims = [d.strip() for d in _DIM_SPLIT.split(dim_part)]
    if len(dims) != 2 or any(d == "" for d in dims):
        raise BattleParseError("尺寸格式为 宽*高，如 100*100")
    width = _parse_number(dims[0], "宽度")
    height = _parse_number(dims[1], "高度")
    if width <= 0 or height <= 0:
        raise BattleParseError("宽和高都必须大于 0")
    if width > MAX_MAP_DIM or height > MAX_MAP_DIM:
        raise BattleParseError(f"宽高不能超过 {int(MAX_MAP_DIM)}")
    return CreateMapSpec(name, width, height)


def parse_point(text: str, command: str) -> PointSpec:
    """解析 ``单位名,x,y``（添加/移动单位）。"""
    parts = _split_fields(
        text, 3, f"格式：{command} 单位名,x,y，如 {command} 哥布林,12,8"
    )
    name = _clean_name(parts[0], "单位名", MAX_TOKEN_NAME_LEN)
    x = _parse_number(parts[1], "x 坐标")
    y = _parse_number(parts[2], "y 坐标")
    return PointSpec(name, x, y)


def parse_two_tokens(text: str) -> tuple[str, str]:
    """解析距离命令的 ``单位A,单位B``。"""
    parts = _split_fields(text, 2, "格式：/距离 单位A,单位B，如 /距离 哥布林,兽人")
    a = _clean_name(parts[0], "单位名", MAX_TOKEN_NAME_LEN)
    b = _clean_name(parts[1], "单位名", MAX_TOKEN_NAME_LEN)
    return a, b


def parse_name_batch(text: str, what: str = "单位名") -> list[str]:
    """解析 ``<<`` 分隔的名称批量（删除单位/删除战斗图），去重保序。"""
    names: list[str] = []
    seen: set[str] = set()
    for chunk in (text or "").split("<<"):
        token = chunk.strip()
        if not token:
            continue
        name = _clean_name(token, what, MAX_TOKEN_NAME_LEN)
        if name not in seen:
            seen.add(name)
            names.append(name)
    if not names:
        raise BattleParseError(f"请填写至少一个{what}，多个用 << 分隔")
    if len(names) > MAX_BATCH_ITEMS:
        raise BattleParseError(f"单次最多操作 {MAX_BATCH_ITEMS} 个{what}")
    return names


def parse_tag_batch(text: str) -> list[TagEntry]:
    """解析 ``<<`` 分隔的标签批量。

    完整条目为 ``单位名,标签``（如 ``哥布林,中毒<<兽人,燃烧``）；同一单位连续
    操作多个标签时，后续条目可省略单位名、只写标签，自动继承最近一个显式单位，
    如 ``牢大,中毒<<燃烧<<虚弱``。注意同一段内仍只允许一个逗号（单位,标签），
    一个单位的多个标签请用 ``<<`` 分隔。
    """
    entries: list[TagEntry] = []
    seen: set[tuple[str, str]] = set()
    current_token: str | None = None

    for chunk in (text or "").split("<<"):
        piece = chunk.strip()
        if not piece:
            continue

        if _COMMA_SPLIT.search(piece):
            parts = _split_fields(
                piece, 2,
                "标签条目格式为 单位名,标签，多个条目用 << 分隔，"
                "如 哥布林,中毒<<兽人,燃烧；同一单位可省略后续单位名，"
                "如 牢大,中毒<<燃烧",
            )
            token = _clean_name(parts[0], "单位名", MAX_TOKEN_NAME_LEN)
            tag = _clean_name(parts[1], "标签", MAX_TAG_LEN)
            current_token = token
        else:
            # 纯标签段：继承上一个显式单位（牢大,标签1<<标签2）
            if current_token is None:
                raise BattleParseError(
                    "第一条标签需写明单位名，格式为 单位名,标签，如 牢大,中毒"
                )
            token = current_token
            tag = _clean_name(piece, "标签", MAX_TAG_LEN)

        key = (token, tag)
        if key not in seen:
            seen.add(key)
            entries.append(TagEntry(token, tag))

    if not entries:
        raise BattleParseError(
            "请填写 单位名,标签，多个条目用 << 分隔，"
            "如 哥布林,中毒<<兽人,燃烧；同一单位可写 牢大,中毒<<燃烧"
        )
    if len(entries) > MAX_BATCH_ITEMS:
        raise BattleParseError(f"单次最多操作 {MAX_BATCH_ITEMS} 条标签")
    return entries
