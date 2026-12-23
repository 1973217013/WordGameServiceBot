"""状态表「新增状态 / 删除状态」的值条目解析中间件（纯函数，不碰数据库）。

一次命令可批量提交多个条目，条目之间用 ``<<`` 分隔。每个条目有两种形态：

1. **普通值**：条目内用逗号（中英文均可）分隔多个标量值，如
   ``金币,钥匙`` 或 ``金币，钥匙``；
2. **命名描述块**：条目以 ``[值名]`` 开头，方括号保留为语法标记，其后到
   条目结束的全部文本都是描述（可跨行、可含逗号），如::

       [治疗药水]
       回复 50 HP

删除时按 ``<<`` 给出要删除的值名；命名块直接给值名即可（无需 ``[]``，
兼容误带方括号）。
"""

import re
from dataclasses import dataclass

BATCH_SEP = "<<"
COMMA_RE = re.compile(r"[,，]")


class StateValueParseError(ValueError):
    """状态值条目解析错误，消息可直接回复用户。"""


@dataclass
class AppendItem:
    """单个追加条目。

    - kind="values"：普通多值，``values`` 为标量字符串列表；
    - kind="block"：命名描述块，``name`` 为值名（不含方括号），``desc`` 为描述。
    """

    kind: str
    values: list[str] | None = None
    name: str | None = None
    desc: str = ""


def split_batches(text: str) -> list[str]:
    """按 ``<<`` 切分批量条目，去掉每段首尾空白与空段。"""
    return [seg.strip() for seg in text.split(BATCH_SEP) if seg.strip()]


def _parse_block(chunk: str) -> AppendItem:
    """解析 ``[值名]描述`` 形态；调用前已确认 chunk 以 ``[`` 开头。"""
    close = chunk.find("]")
    if close == -1:
        raise StateValueParseError("命名块缺少闭合的右方括号 ]")

    name = chunk[1:close].strip()
    if not name:
        raise StateValueParseError("方括号内的值名不能为空")

    # ] 之后的换行/空白属于分隔，描述正文保留其内部换行
    desc = chunk[close + 1:].strip()
    return AppendItem(kind="block", name=name, desc=desc)


def parse_append_text(text: str) -> list[AppendItem]:
    """把「新增状态」的值正文解析为有序条目列表。"""
    if not text or not text.strip():
        raise StateValueParseError("缺少要新增的值")

    items: list[AppendItem] = []
    for chunk in split_batches(text):
        if chunk.startswith("["):
            items.append(_parse_block(chunk))
            continue

        values = [v.strip() for v in COMMA_RE.split(chunk) if v.strip()]
        if not values:
            raise StateValueParseError("存在空的值条目，请检查逗号或 << 分隔")
        items.append(AppendItem(kind="values", values=values))

    if not items:
        raise StateValueParseError("缺少要新增的值")
    return items


def parse_delete_names(text: str) -> list[str]:
    """把「删除状态」的值正文解析为待删除值名列表（按 ``<<`` 分隔）。

    命名块删除无需 ``[]``；若用户误写成 ``[名字]``，自动剥去外层方括号。
    """
    if not text or not text.strip():
        return []

    names: list[str] = []
    for chunk in split_batches(text):
        name = chunk.strip()
        if len(name) >= 2 and name.startswith("[") and name.endswith("]"):
            name = name[1:-1].strip()
        if name:
            names.append(name)
    return names
