"""/help 指令树的路径解析与渲染（纯函数，不依赖 NoneBot / 文件 IO）。

``help.json`` 是一棵名称树，每个节点只有两个字段：

- ``描述``：该节点的说明文本（可为空）；
- ``下一级``：``{子名称: 子节点}``，叶子命令为空 dict。

路径分隔沿用项目地址中间件的约定：单 ``>`` 与双 ``>>`` 等价，
例如 ``rpg指令集>角色卡>>新建角色卡``；每段去空白，空段忽略。

渲染只导出 JSON 中的非空值，不输出“描述”“下一级”这些键名：

- 定位到节点后，描述非空则输出描述文本；
- ``下一级`` 非空则在描述后逐行列出子项名称（目录浏览，不展开子项内容）；
- 未给路径时停在虚拟根，只列出顶层指令集名称。
"""

from __future__ import annotations

DESC_KEY = "描述"
CHILDREN_KEY = "下一级"


class HelpPathError(ValueError):
    """help 路径错误，消息可直接回复用户。"""


def split_help_path(text: str) -> list[str]:
    """把 ``a>>b>c`` 拆成 ``["a", "b", "c"]``。

    与 ``path_locator.locate_field`` 的拆分方式一致：按 ``>`` 切分后
    去除空白与空段，因此连续的 ``>>`` 不会产生空层级。
    """
    return [seg.strip() for seg in (text or "").split(">") if seg.strip()]


def _desc_of(node: dict) -> str:
    value = node.get(DESC_KEY, "")
    return value.strip() if isinstance(value, str) else ""


def _children_of(node: dict) -> dict:
    children = node.get(CHILDREN_KEY, {})
    return children if isinstance(children, dict) else {}


def resolve_node(tree: dict, segments: list[str]) -> tuple[dict, list[str]]:
    """按段在树中逐级定位，返回 ``(节点, 已走名称路径)``。

    根 ``tree`` 是 ``help.json`` 的最外层映射（顶层指令集 -> 节点）。
    任一级无法匹配时抛 :class:`HelpPathError`，并列出当前级可选项。
    """
    current: dict = {DESC_KEY: "", CHILDREN_KEY: tree}
    walked: list[str] = []

    for name in segments:
        children = _children_of(current)

        if not children:
            leaf_name = walked[-1] if walked else "该项"
            raise HelpPathError(f"“{leaf_name}”是具体指令，下面没有子项，无需继续追加层级")

        if name not in children:
            options = "、".join(children.keys())
            location = ">>".join(walked) if walked else "根目录"
            hint = f"当前可选项：{options}" if options else "该节点下没有子项"
            raise HelpPathError(
                f"在 {location} 下未找到“{name}”。\n{hint}"
            )

        current = children[name]
        walked.append(name)

    return current, walked


def render_node(node: dict) -> str:
    """把定位到的节点渲染为纯文本：描述在前，子项名称逐行在后。"""
    parts: list[str] = []

    desc = _desc_of(node)
    if desc:
        parts.append(desc)

    names = [str(name).strip() for name in _children_of(node).keys()]
    names = [name for name in names if name]
    if names:
        if desc:
            parts.append("")
        parts.extend(names)

    if not parts:
        return "该项暂无帮助内容"
    return "\n".join(parts)


def render_help(tree: dict, text: str) -> str:
    """解析完整用户参数并返回应发送的帮助文本。"""
    segments = split_help_path(text)
    node, _ = resolve_node(tree, segments)
    return render_node(node)
