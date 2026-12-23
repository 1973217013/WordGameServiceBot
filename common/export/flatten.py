"""导出数据清洗：把玩家自定义 JSON 摊平成二维表。

角色卡 / 状态表的 ``data`` 是按标题层级嵌套的 dict，叶子是字符串或数值；
背包等表的 JSON 是物品计数 map。导出 CSV 时不保留 ``{}`` 结构：

- 嵌套 dict 展开为 ``标题 / 子标题 / 字段`` 形式的列路径；
- 标量列表用 ``；`` 连接；
-  dict 列表等复杂结构压成 ``键:值`` 文本，多条用 `` | `` 分隔，
  保证单元格内不再出现花括号。

字段值本身的文字不做改写（换行由 CSV 标准引号包裹保留）。
"""

from __future__ import annotations

from typing import Any

PATH_SEP = " / "
LIST_SEP = "；"
ITEM_SEP = " | "
PAIR_SEP = "，"


def _scalar_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        # 业务值当前只有 str/int/float，bool 仅为防御；不做语义翻译。
        return "true" if value else "false"
    return str(value)


def _compact(value: Any) -> str:
    """把无法按列展开的复合值压成不含花括号的单行文本。"""
    if isinstance(value, dict):
        parts = [
            f"{key}:{_compact(sub)}" for key, sub in value.items()
        ]
        return PAIR_SEP.join(parts)
    if isinstance(value, list):
        return ITEM_SEP.join(_compact(item) for item in value)
    return _scalar_text(value)


def flatten_json(data: Any, sep: str = PATH_SEP) -> dict[str, str]:
    """把任意 JSON 对象摊平为 ``{列路径: 文本值}``。

    空 dict / 空列表对应空字符串列；根级非对象时以空路径返回单值。
    """
    result: dict[str, str] = {}

    def walk(node: Any, path: list[str]) -> None:
        if isinstance(node, dict):
            if not node:
                if path:
                    result[sep.join(path)] = ""
                return
            for key, sub in node.items():
                walk(sub, path + [str(key)])
        elif isinstance(node, list):
            if not node:
                if path:
                    result[sep.join(path)] = ""
                return
            if all(not isinstance(item, (dict, list)) for item in node):
                result[sep.join(path)] = LIST_SEP.join(
                    _scalar_text(item) for item in node
                )
            else:
                result[sep.join(path)] = ITEM_SEP.join(
                    _compact(item) for item in node
                )
        else:
            result[sep.join(path)] = _scalar_text(node)

    if isinstance(data, dict):
        walk(data, [])
    else:
        walk(data, [])
    return result
