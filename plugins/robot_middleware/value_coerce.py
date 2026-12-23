"""字段值类型解析中间件。

按 field_defs 声明的 value_type（str/int/float）把玩家填入的原始文本转换为
对应的 Python 值：

- int：仅接受整数，返回 int；
- float：接受整数或小数，返回 float 并统一保留两位小数；
- str：原样保留为字符串。

非法输入抛出 ValueTypeError，消息可直接回复用户。本模块为纯函数、不依赖
NoneBot 运行时，可在任意插件中复用。
"""

import re

INT_RE = re.compile(r"^[+-]?\d+$")
NUMBER_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")


class ValueTypeError(ValueError):
    """值类型转换错误，消息可直接回复用户。"""


def _to_int(text: str) -> int:
    if not INT_RE.fullmatch(text):
        raise ValueTypeError("该字段必须填写整数")
    return int(text)


def _to_float(text: str) -> float:
    if not NUMBER_RE.fullmatch(text):
        raise ValueTypeError("该字段必须填写数字")
    return round(float(text), 2)


def coerce_value(raw, value_type: str = "str"):
    """按声明类型转换原始值，返回 int / float / str。"""
    text = str(raw).strip()
    if value_type == "int":
        return _to_int(text)
    if value_type == "float":
        return _to_float(text)
    if value_type == "str":
        return text
    raise ValueTypeError(f"不支持的字段值类型：{value_type}")


def format_value(value) -> str:
    """渲染用：float 固定两位小数，其余直接转字符串。"""
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)
