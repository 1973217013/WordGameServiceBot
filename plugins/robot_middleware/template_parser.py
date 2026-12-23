import re
from dataclasses import dataclass, field

HEADING_PATTERN = re.compile(r"^(#+)\s*(.*)$")

VALID_VALUE_TYPES = ("str", "int", "float")


class TemplateParseError(ValueError):
    """模板语法错误，消息可直接回复用户。"""


def normalize_title_label(label: str) -> str:
    """标题标签：英文冒号统一为中文冒号；无冒号时原样保留，不补充。"""
    return label.strip().replace(":", "：")


def normalize_field_label(label: str) -> str:
    """字段标签：英文冒号统一为中文冒号；若无任何冒号，末尾补一个中文冒号。"""
    normalized = label.strip().replace(":", "：")
    if "：" not in normalized:
        normalized += "："
    return normalized


@dataclass
class DeclaredField:
    """模板中声明的字段：规范化字段名（带中文冒号）+ 值类型。"""

    label: str
    value_type: str = "str"  # str / int / float


@dataclass
class SchemaNode:
    level: int
    title: str
    fields: list[DeclaredField] = field(default_factory=list)
    children: list["SchemaNode"] = field(default_factory=list)


def parse_field_declaration(line: str) -> DeclaredField:
    """解析单行字段声明，默认 str。

    冒号后接类型标记，中英文冒号均可：字段名：int、字段名:float；
    冒号后为空、写 str，或整行无冒号，均按 str 处理。
    """
    text = line.strip()
    positions = [p for p in (text.find("："), text.find(":")) if p >= 0]

    if positions:
        pos = min(positions)
        name_part = text[:pos].strip()
        type_token = text[pos + 1:].strip().lower()
        if type_token in ("", "str"):
            value_type = "str"
        elif type_token in ("int", "float"):
            value_type = type_token
        else:
            raise TemplateParseError(
                f"不支持的字段类型“{type_token}”，可选 int、float、str"
            )
    else:
        name_part = text
        value_type = "str"

    if not name_part:
        raise TemplateParseError("字段名不能为空")
    return DeclaredField(normalize_field_label(name_part), value_type)


def parse_template(text: str) -> list[SchemaNode]:
    """按行解析层级模板，返回一级目录节点列表（根）。

    - 标题行：一个或多个 # 开头，# 数量即层级，其后为标题文本
    - 字段行：非空、非标题行，归属当前栈顶目录；冒号后可写 int/float 声明值类型
    - 同级标题视为新目录；更浅标题触发栈回退
    - 层级必须连续：顶层标题为单个 #，子标题只能比父标题深一级，禁止跳级
    """
    roots: list[SchemaNode] = []
    stack: list[SchemaNode] = []

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue

        match = HEADING_PATTERN.match(line)
        if match:
            level = len(match.group(1))
            title = normalize_title_label(match.group(2))
            if not title:
                raise TemplateParseError(f"第 {line_no} 行标题为空")

            while stack and stack[-1].level >= level:
                stack.pop()

            parent_level = stack[-1].level if stack else 0
            if level != parent_level + 1:
                if parent_level == 0:
                    raise TemplateParseError(
                        f"第 {line_no} 行标题“{title}”层级错误："
                        f"顶层标题必须以单个 # 开头，不能使用 {level} 个 #"
                    )
                raise TemplateParseError(
                    f"第 {line_no} 行标题“{title}”层级跳跃："
                    f"第 {parent_level} 级目录下不能直接出现第 {level} 级标题，"
                    f"缺少第 {parent_level + 1} 级标题"
                )

            node = SchemaNode(level=level, title=title)
            if stack:
                stack[-1].children.append(node)
            else:
                roots.append(node)
            stack.append(node)
        else:
            if not stack:
                raise TemplateParseError(f"第 {line_no} 行字段没有所属目录")
            try:
                declared = parse_field_declaration(line)
            except TemplateParseError as e:
                raise TemplateParseError(f"第 {line_no} 行 {e}") from e
            stack[-1].fields.append(declared)

    return roots


def flatten_nodes(nodes: list[SchemaNode]) -> list[SchemaNode]:
    """深度优先展平，便于后续按顺序写入 field_defs。"""
    result: list[SchemaNode] = []
    for node in nodes:
        result.append(node)
        result.extend(flatten_nodes(node.children))
    return result
