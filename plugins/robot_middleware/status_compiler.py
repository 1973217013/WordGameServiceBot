"""状态表模板预编译中间件（纯结构校验，不碰任何真实数据）。

管理员用与角色卡模板相同的 ``# 标题 + 字段`` 语法编写状态表模板，字段分两类：

- 普通字段：默认 str，可在冒号后显式声明 int / float；
- 关联字段：冒号后以 ``<关联>`` 开头，其后是表达式。表达式只有一个引用时为
  直接关联（direct），含运算符时为计算关联（computed）。

预编译在入库前完成：

1. 调 ``calc_parser`` 解析表达式；
2. 解析每个 ``模板>>字段路径`` 引用，校验模板/字段存在且唯一定位；
3. 类型规则——直接引用类型等于目标类型；计算表达式操作数必须是数值，
   出现 str 拒绝，全 int 推 int，含 float 推 float（int 间除法按整除）。

任一错误抛 StatusCompileError、整个模板拒绝；全部通过才产出可入库的
CompiledNode 树。本模块为纯函数，不连接数据库，角色卡模板定义由 repo 层
组装后传入。
"""

from dataclasses import dataclass, field

from plugins.robot_middleware.calc_parser import (
    BinOpNode,
    CalcParseError,
    ConstNode,
    RefNode,
    dump_ast,
    parse as calc_parse,
)
# 复用路径定位：单段全树扫描消歧、多段逐级定位，行为与修改角色卡一致
from plugins.robot_middleware.path_locator import FieldPathError, locate_field
from plugins.robot_middleware.template_parser import (
    HEADING_PATTERN,
    normalize_field_label,
    normalize_title_label,
)

BIND_MARKER = "<关联>"


class StatusCompileError(ValueError):
    """状态表模板预编译错误，消息可直接回复用户。"""


@dataclass
class StatusFieldDecl:
    """解析阶段的状态字段。

    - 普通字段：bind_expr 为 None，value_type 即最终类型；
    - 关联字段：bind_expr 为表达式，explicit_type 记录用户显式声明的类型
      （未显式声明则为 None），编译时与表达式推导类型校验。
    """

    label: str
    value_type: str = "str"
    bind_type: str = "none"  # none/direct/computed
    bind_expr: str | None = None
    explicit_type: str | None = None


@dataclass
class StatusSchemaNode:
    level: int
    title: str
    fields: list[StatusFieldDecl] = field(default_factory=list)
    children: list["StatusSchemaNode"] = field(default_factory=list)


@dataclass
class CompiledField:
    """编译完成、可直接写入 field_defs 的字段；bind_ast 已序列化为 JSON 字符串。"""

    label: str
    value_type: str
    bind_type: str
    bind_expr: str | None
    bind_ast: str | None


@dataclass
class CompiledNode:
    title: str
    fields: list[CompiledField]
    children: list["CompiledNode"]
    # 实体级标记（目前仅物品使用，如 "no_consume"）；状态表模板恒为空
    flags: tuple[str, ...] = ()


def parse_status_declaration(rest: str, label: str) -> StatusFieldDecl:
    """解析字段声明部分（冒号右侧），label 为已规范化的字段名。

    支持的写法：
    - 普通字段：``str`` / ``int`` / ``float`` / 空（默认 str）；
    - 关联字段：``<关联>表达式``，类型自动推导；
    - 显式类型 + 关联（空格分隔）：``int <关联>表达式`` 等。
    """
    rest = rest.strip()

    if BIND_MARKER in rest:
        before, _, after = rest.partition(BIND_MARKER)
        before = before.strip()
        expr = after.strip()
        if not expr:
            raise StatusCompileError(f"字段“{label}”的关联表达式为空")

        if before == "":
            # 无显式类型，交给编译期推导
            return StatusFieldDecl(label, bind_expr=expr)
        if before in ("str", "int", "float"):
            return StatusFieldDecl(
                label,
                value_type=before,
                bind_expr=expr,
                explicit_type=before,
            )
        raise StatusCompileError(
            f"字段“{label}”不支持的类型“{before}”，可选 int、float、str"
        )

    if rest in ("", "str"):
        return StatusFieldDecl(label, value_type="str")
    if rest in ("int", "float"):
        return StatusFieldDecl(label, value_type=rest, explicit_type=rest)
    raise StatusCompileError(
        f"字段“{label}”不支持的声明“{rest}”，可选 int、float、str；"
        "关联字段请以 <关联> 开头"
    )


def parse_status_field(line: str) -> StatusFieldDecl:
    """解析单行状态字段，区分普通字段与 <关联> 字段。"""
    text = line.strip()
    positions = [p for p in (text.find("："), text.find(":")) if p >= 0]
    if positions:
        pos = min(positions)
        name_part = text[:pos].strip()
        rest = text[pos + 1:].strip()
    else:
        name_part = text
        rest = ""

    if not name_part:
        raise StatusCompileError("字段名不能为空")
    label = normalize_field_label(name_part)
    return parse_status_declaration(rest, label)


def parse_status_template(text: str) -> StatusSchemaNode:
    """按行解析状态表模板，返回虚拟根（title 为空，不入库）。

    - 字段可直接写在根下（无需 # 目录），也可写在任意层级目录内；
    - 标题行 # 维护层级，规则同角色卡模板（禁止跳级）；
    - 整行以 <关联> 开头视为上一个字段的续行（换行写法），把表达式并入该字段。
    """
    root = StatusSchemaNode(level=0, title="")
    stack: list[StatusSchemaNode] = [root]

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue

        match = HEADING_PATTERN.match(line)
        if match:
            level = len(match.group(1))
            title = normalize_title_label(match.group(2))
            if not title:
                raise StatusCompileError(f"第 {line_no} 行标题为空")

            # 回退到该层级之上（始终保留栈底虚拟根）
            while len(stack) > 1 and stack[-1].level >= level:
                stack.pop()
            parent_level = stack[-1].level
            if level != parent_level + 1:
                if parent_level == 0:
                    raise StatusCompileError(
                        f"第 {line_no} 行标题“{title}”层级错误："
                        "顶层标题必须以单个 # 开头"
                    )
                raise StatusCompileError(
                    f"第 {line_no} 行标题“{title}”层级跳跃："
                    f"缺少第 {parent_level + 1} 级标题"
                )

            node = StatusSchemaNode(level=level, title=title)
            stack[-1].children.append(node)
            stack.append(node)
            continue

        # 续行：整行以 <关联> 开头，并入当前容器内上一个字段
        if line.startswith(BIND_MARKER):
            expr = line[len(BIND_MARKER):].strip()
            if not expr:
                raise StatusCompileError(f"第 {line_no} 行关联表达式为空")
            if not stack[-1].fields:
                raise StatusCompileError(
                    f"第 {line_no} 行的 <关联> 没有可归属的字段，"
                    "应写在某个字段声明之后"
                )
            target = stack[-1].fields[-1]
            if target.bind_expr is not None:
                raise StatusCompileError(
                    f"第 {line_no} 行字段“{target.label}”重复指定关联"
                )
            target.bind_expr = expr
            target.explicit_type = target.value_type
            continue

        # 普通字段行（根级或目录内）
        try:
            declared = parse_status_field(line)
        except StatusCompileError as e:
            raise StatusCompileError(f"第 {line_no} 行 {e}") from e
        stack[-1].fields.append(declared)

    return root


class CardTemplateIndex:
    """角色卡模板引用环境：按模板昵称在其字段树中定位引用并返回值类型。"""

    def __init__(self, card_templates: dict):
        # 结构：{模板名: {"nodes": {id: {parent_id,label,field_type,value_type}},
        #                "roots": [id, ...]}}
        self._templates = card_templates

    def resolve(self, ref: RefNode) -> str:
        template = self._templates.get(ref.template)
        if template is None:
            raise StatusCompileError(
                f"引用的角色卡模板“{ref.template}”不存在"
            )

        # 单段路径全树扫描消歧、多段路径逐级定位，全部走 path_locator
        nodes = template["nodes"]
        try:
            located = locate_field(nodes, ">".join(ref.path))
        except FieldPathError as e:
            raise StatusCompileError(str(e)) from e
        return nodes[located.node_id]["value_type"]


def _infer_type(node: object, index: CardTemplateIndex, field_label: str) -> str:
    """递归类型校验与推导：返回该表达式结果类型；str 参与计算即拒绝。"""
    if isinstance(node, RefNode):
        return index.resolve(node)
    if isinstance(node, ConstNode):
        return "float" if isinstance(node.value, float) else "int"
    if isinstance(node, BinOpNode):
        left_type = _infer_type(node.left, index, field_label)
        right_type = _infer_type(node.right, index, field_label)
        if left_type == "str" or right_type == "str":
            raise StatusCompileError(
                f"字段“{field_label}”的计算表达式包含文本（str）字段，文本不能参与算术计算"
            )
        # 所有运算符统一：含 float 结果为 float，否则为 int（int/int 即整除，运行时按 // 求值）
        if left_type == "float" or right_type == "float":
            return "float"
        return "int"
    raise StatusCompileError("表达式存在未知节点，无法推导类型")


def _compile_field(decl: StatusFieldDecl, index: CardTemplateIndex) -> CompiledField:
    # 普通字段：原样保留声明类型
    if decl.bind_expr is None:
        return CompiledField(
            label=decl.label,
            value_type=decl.value_type,
            bind_type="none",
            bind_expr=None,
            bind_ast=None,
        )

    try:
        ast = calc_parse(decl.bind_expr)
    except CalcParseError as e:
        raise StatusCompileError(
            f"字段“{decl.label}”表达式语法错误：{e}"
        ) from e

    # 单引用为直接关联，其余为计算关联；类型统一由表达式推导
    bind_type = "direct" if isinstance(ast, RefNode) else "computed"
    inferred = _infer_type(ast, index, decl.label)

    # 显式声明类型与推导结果不一致即拒绝，防止用户写错
    if decl.explicit_type is not None and decl.explicit_type != inferred:
        raise StatusCompileError(
            f"字段“{decl.label}”声明类型为 {decl.explicit_type}，"
            f"但表达式推导结果为 {inferred}，请核对"
        )

    return CompiledField(
        label=decl.label,
        value_type=inferred,
        bind_type=bind_type,
        bind_expr=decl.bind_expr,
        bind_ast=dump_ast(ast),
    )


def compile_status_template(text: str, card_templates: dict) -> CompiledNode:
    """预编译入口：解析状态表模板并校验全部关联，返回可入库的虚拟根 CompiledNode。"""
    schema = parse_status_template(text)
    index = CardTemplateIndex(card_templates)

    def compile_node(node: StatusSchemaNode) -> CompiledNode:
        compiled_fields = [_compile_field(decl, index) for decl in node.fields]
        return CompiledNode(
            title=node.title,
            fields=compiled_fields,
            children=[compile_node(child) for child in node.children],
        )

    return compile_node(schema)
