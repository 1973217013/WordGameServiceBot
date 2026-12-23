"""字段路径定位中间件。

玩家/管理员用 ``>`` 分隔的地址在模板字段树中定位一个可修改的文本字段，
规则类似文件路径：

- 完整地址逐级匹配，天然消歧；
- 仅给单个字段名时，扫描整棵树，若存在多个同名字段则抛出歧义异常，
  要求用户给出准确地址；唯一匹配时直接定位。

本模块只做纯定位，不读写数据库；输入的 nodes 为 field_defs 的内存结构，
返回的 label_path 是 field_defs 节点的真实 label 序列，供数据层在 JSON 树上寻址。
"""

from dataclasses import dataclass


class FieldPathError(ValueError):
    """字段路径错误，消息可直接回复用户。"""


@dataclass
class LocatedField:
    node_id: int
    label_path: list[str]  # 从根到该 text 节点的真实 label 序列


def _match_key(label: str) -> str:
    """宽松匹配键：统一中英文冒号并去掉结尾冒号，使“攻击”可匹配“攻击：”。"""
    return label.strip().replace(":", "：").rstrip("：")


def _label_path(nodes: dict, node_id: int) -> list[str]:
    chain: list[str] = []
    cur = node_id
    while cur is not None:
        node = nodes[cur]
        chain.append(node["label"])
        cur = node["parent_id"]
    chain.reverse()
    return chain


def _readable_path(nodes: dict, node_id: int) -> str:
    return ">".join(_label_path(nodes, node_id))


def _locate_single(nodes: dict, segment: str) -> LocatedField:
    key = _match_key(segment)
    text_matches = [
        nid
        for nid, node in nodes.items()
        if node["field_type"] == "text" and _match_key(node["label"]) == key
    ]
    if len(text_matches) > 1:
        addrs = "\n".join(
            f"· {_readable_path(nodes, nid)}" for nid in text_matches
        )
        raise FieldPathError(
            f"字段“{segment}”存在多个同名字段，请使用准确地址：\n{addrs}"
        )
    if len(text_matches) == 1:
        nid = text_matches[0]
        return LocatedField(nid, _label_path(nodes, nid))

    # 没有文本字段匹配：检查用户输入的是否为目录名
    group_matches = [
        nid
        for nid, node in nodes.items()
        if node["field_type"] == "group" and _match_key(node["label"]) == key
    ]
    if group_matches:
        raise FieldPathError(
            f"“{segment}”是目录而非字段，请继续向下定位到具体字段"
        )
    raise FieldPathError(f"字段“{segment}”不存在，请核对模板")


def _locate_by_path(nodes: dict, segments: list[str]) -> LocatedField:
    current_ids = [
        nid for nid, node in nodes.items() if node["parent_id"] is None
    ]
    chosen: int | None = None

    for depth, seg in enumerate(segments):
        key = _match_key(seg)
        hits = [
            nid for nid in current_ids if _match_key(nodes[nid]["label"]) == key
        ]
        if not hits:
            raise FieldPathError(
                f"路径第 {depth + 1} 段“{seg}”无法匹配，请检查地址"
            )
        if len(hits) > 1:
            raise FieldPathError(
                f"路径第 {depth + 1} 段“{seg}”存在同名节点，请核对模板"
            )
        chosen = hits[0]
        current_ids = [
            nid for nid, node in nodes.items() if node["parent_id"] == chosen
        ]

    if chosen is None or nodes[chosen]["field_type"] != "text":
        raise FieldPathError("定位到的是目录而非字段，请继续向下定位到具体字段")
    return LocatedField(chosen, _label_path(nodes, chosen))


def locate_field(nodes: dict, user_path: str) -> LocatedField:
    """按用户给出的地址定位文本字段。

    user_path 为已去除卡名与新值的地址部分，可能是单字段或含 ``>`` 的完整地址。
    """
    segments = [s.strip() for s in user_path.split(">") if s.strip()]
    if not segments:
        raise FieldPathError("字段路径为空")
    if len(segments) == 1:
        return _locate_single(nodes, segments[0])
    return _locate_by_path(nodes, segments)
