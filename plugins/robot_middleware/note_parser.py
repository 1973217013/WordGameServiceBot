"""集合 / 自由卡片命令参数解析（纯函数，不访问数据库）。

语法约定：

- 新建 / 修改卡片：首行卡名（**不允许空白字符**），换行后全部为卡片正文，正文可多行；
  修改复用同一解析，按卡名定位后整体覆盖；
- 查看 / 删除单个名字：取首行；
- 批量删除：名字用 ``<<`` 分隔；
- 向集合添加 / 移除卡片：``集名>>卡片1<<卡片2``（``>>`` 两侧空格宽松），两者共用解析。

卡名 / 集名禁止逗号、星号、尖括号与换行，避免与 ``>>``、``<<`` 等分隔语法冲突；
卡片正文是首行之后的自由文本，不做这些字符限制。
"""

import re

MAX_CARD_NAME_LEN = 20
MAX_COLLECTION_NAME_LEN = 20
MAX_CARD_CONTENT_LEN = 3000
MAX_BATCH_ITEMS = 100

_WHITESPACE_RE = re.compile(r"\s")
_ARROW_SPACE_RE = re.compile(r"\s*>\s*")

# 名字中不允许出现的分隔字符（与战斗图 / 物品集保持一致）。
_FORBIDDEN_CHARS = ("<<", ">>", ",", "，", "*", "＊", "<", ">", "\n", "\r")


class NoteParseError(ValueError):
    """集合 / 卡片参数错误，消息可直接回复用户。"""


def _clean_name(
    text: str,
    what: str,
    max_len: int,
    *,
    forbid_whitespace: bool = False,
) -> str:
    name = (text or "").strip()
    if not name:
        raise NoteParseError(f"{what}不能为空")
    if forbid_whitespace and _WHITESPACE_RE.search(name):
        raise NoteParseError(
            f"{what}不能包含空格；请把卡片内容放到卡名的下一行"
        )
    for bad in _FORBIDDEN_CHARS:
        if bad in name:
            raise NoteParseError(
                f"{what}不能包含逗号、星号、尖括号或换行等分隔字符"
            )
    if len(name) > max_len:
        raise NoteParseError(f"{what}最长 {max_len} 个字符")
    return name


def parse_card_create(text: str) -> tuple[str, str]:
    """解析 ``首行卡名\\n正文``，返回 (卡名, 正文)。"""
    lines = (text or "").splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)

    if not lines:
        raise NoteParseError("格式：/新建卡片 卡片名（换行）卡片内容")

    name = _clean_name(
        lines[0], "卡片名", MAX_CARD_NAME_LEN, forbid_whitespace=True
    )
    content = "\n".join(lines[1:]).strip()
    if not content:
        raise NoteParseError("请在卡片名下方换行填写卡片内容")
    if len(content) > MAX_CARD_CONTENT_LEN:
        raise NoteParseError(f"卡片内容最长 {MAX_CARD_CONTENT_LEN} 字")
    return name, content


def parse_optional_name(
    text: str,
    what: str,
    max_len: int,
    *,
    forbid_whitespace: bool = False,
) -> str | None:
    """查看命令的可选名字：空白表示不带名（列表）。"""
    raw = (text or "").strip()
    if not raw:
        return None
    first = raw.splitlines()[0].strip()
    return _clean_name(
        first, what, max_len, forbid_whitespace=forbid_whitespace
    )


def parse_name_batch(
    text: str,
    what: str,
    max_len: int,
    *,
    forbid_whitespace: bool = False,
) -> list[str]:
    """解析 ``<<`` 分隔的名字批量（删除卡片 / 集合），去重保序。"""
    names: list[str] = []
    seen: set[str] = set()
    for chunk in (text or "").split("<<"):
        piece = chunk.strip()
        if not piece:
            continue
        name = _clean_name(
            piece, what, max_len, forbid_whitespace=forbid_whitespace
        )
        if name not in seen:
            seen.add(name)
            names.append(name)

    if not names:
        raise NoteParseError(f"请填写至少一个{what}，多个用 << 分隔")
    if len(names) > MAX_BATCH_ITEMS:
        raise NoteParseError(f"单次最多操作 {MAX_BATCH_ITEMS} 个{what}")
    return names


def parse_collection_add(text: str) -> tuple[str, list[str]]:
    """解析 ``集名>>卡片1<<卡片2``，返回 (集名, 卡片名列表)。"""
    compact = _ARROW_SPACE_RE.sub(">", (text or "").strip())
    if ">>" not in compact:
        raise NoteParseError("格式：/添加卡片 集名>>卡片1<<卡片2")

    set_name, _, rest = compact.partition(">>")
    collection = _clean_name(
        set_name.strip(), "集合名", MAX_COLLECTION_NAME_LEN
    )

    card_names: list[str] = []
    seen: set[str] = set()
    for part in rest.split("<<"):
        piece = part.strip()
        if not piece:
            continue
        name = _clean_name(
            piece, "卡片名", MAX_CARD_NAME_LEN, forbid_whitespace=True
        )
        if name not in seen:
            seen.add(name)
            card_names.append(name)

    if not card_names:
        raise NoteParseError("缺少要添加的卡片名，多个卡片用 << 分隔")
    if len(card_names) > MAX_BATCH_ITEMS:
        raise NoteParseError(f"单次最多添加 {MAX_BATCH_ITEMS} 张卡片")
    return collection, card_names
