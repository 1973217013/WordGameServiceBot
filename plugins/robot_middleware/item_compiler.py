"""物品模板预编译中间件（纯结构校验，不碰任何真实数据、不触发任何效果）。

物品模板沿用角色卡/状态表模板的 ``# 标题 + 字段`` 结构，字段有三种绑定：

- 普通字段：默认 str，可在冒号后显式声明 int / float；
- 关联字段 ``<关联>表达式``：引用角色卡/状态表字段，规则与状态表一致
  （单引用 direct、含运算符 computed，str 不参与算术）；
- 影响字段 ``<影响>表达式``：声明未来某个触发时机对角色卡/状态表数值字段
  做怎样的运算。本阶段**只解析、校验并保存 AST**，不执行、不写玩家数据；
  触发时机由后续需求接入。

``<关联>`` 与 ``<影响>`` 可在同一物品模板的不同字段共存，但同一字段只能
选择一种绑定。影响表达式引用的目标必须是 int / float 数值字段。

引用环境由 repo 层组装（同时包含 kind='card' 与 kind='status' 的模板字段），
本模块不连接数据库。
"""

from dataclasses import dataclass, field

from plugins.robot_middleware.calc_parser import (
    CalcParseError,
    RefNode,
    dump_ast,
    parse as calc_parse,
)
from plugins.robot_middleware.path_locator import FieldPathError, locate_field
from plugins.robot_middleware.status_compiler import (
    CompiledField,
    CompiledNode,
    StatusCompileError,
    _infer_type,
)
from plugins.robot_middleware.template_parser import (
    HEADING_PATTERN,
    normalize_field_label,
    normalize_title_label,
)

ASSOC_MARKER = "<关联>"
EFFECT_MARKER = "<影响>"
# 物品级标记：独立成行出现，表示使用后不被消耗（不参与字段绑定/表达式）
NO_CONSUME_MARKER = "<不消耗>"
FLAG_NO_CONSUME = "no_consume"

# field_defs.bind_type 取值：none/direct/computed/effect
EFFECT_BIND_TYPE = "effect"

# 绑定标记 -> 解析阶段 binding 取值
_BINDING_ASSOC = "assoc"
_BINDING_EFFECT = "effect"


class ItemCompileError(ValueError):
    """物品模板预编译错误，消息可直接回复用户。"""


@dataclass
class ItemFieldDecl:
    """解析阶段的物品字段。

    - binding="none"：普通字段；
    - binding="assoc"：``<关联>``，编译后 bind_type 为 direct/computed；
    - binding="effect"：``<影响>``，编译后 bind_type 固定为 effect。
    """

    label: str
    value_type: str = "str"
    explicit_type: str | None = None
    binding: str = "none"
    expr: str | None = None


@dataclass
class ItemSchemaNode:
    level: int
    title: str
    fields: list[ItemFieldDecl] = field(default_factory=list)
    children: list["ItemSchemaNode"] = field(default_factory=list)
    # 仅虚拟根使用：物品级标记（如 no_consume）
    flags: list[str] = field(default_factory=list)


class RefTemplateIndex:
    """角色卡 + 状态表模板引用环境，按模板昵称定位字段值类型。"""

    def __init__(self, templates: dict):
        # {模板名: {"nodes": {id: {parent_id,label,field_type,value_type}}}}
        self._templates = templates

    def resolve(self, ref: RefNode) -> str:
        template = self._templates.get(ref.template)
        if template is None:
            raise ItemCompileError(
                f"引用的角色卡/状态表模板“{ref.template}”不存在"
            )

        nodes = template["nodes"]
        try:
            located = locate_field(nodes, ">".join(ref.path))
        except FieldPathError as e:
            raise ItemCompileError(str(e)) from e
        return nodes[located.node_id]["value_type"]


def parse_item_declaration(rest: str, label: str) -> ItemFieldDecl:
    """解析冒号右侧声明，支持普通类型、``<关联>``、``<影响>`` 与可选显式类型。"""
    rest = rest.strip()

    has_assoc = ASSOC_MARKER in rest
    has_effect = EFFECT_MARKER in rest
    if has_assoc and has_effect:
        raise ItemCompileError(
            f"字段“{label}”不能同时声明 <关联> 和 <影响>，一个字段只能选择一种绑定"
        )

    if has_assoc or has_effect:
        marker = ASSOC_MARKER if has_assoc else EFFECT_MARKER
        binding = _BINDING_ASSOC if has_assoc else _BINDING_EFFECT
        before, _, after = rest.partition(marker)
        before = before.strip()
        expr = after.strip()
        if not expr:
            raise ItemCompileError(f"字段“{label}”的{marker}表达式为空")

        explicit_type = None
        value_type = "str"
        if before:
            if before not in ("str", "int", "float"):
                raise ItemCompileError(
                    f"字段“{label}”不支持的类型“{before}”，可选 int、float、str"
                )
            explicit_type = before
            value_type = before

        return ItemFieldDecl(
            label=label,
            value_type=value_type,
            explicit_type=explicit_type,
            binding=binding,
            expr=expr,
        )

    if rest in ("", "str"):
        return ItemFieldDecl(label, value_type="str")
    if rest in ("int", "float"):
        return ItemFieldDecl(label, value_type=rest, explicit_type=rest)
    raise ItemCompileError(
        f"字段“{label}”不支持的声明“{rest}”，可选 int、float、str，"
        "或使用 <关联>/<影响> 表达式"
    )


def parse_item_field(line: str) -> ItemFieldDecl:
    """解析单行物品字段（字段名：声明）。"""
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
        raise ItemCompileError("字段名不能为空")
    return parse_item_declaration(rest, normalize_field_label(name_part))


def _match_continuation(line: str) -> tuple[str, str] | None:
    """整行以 <关联>/<影响> 开头时视为上一字段的续行，返回 (binding, 表达式)。"""
    if line.startswith(ASSOC_MARKER):
        return _BINDING_ASSOC, line[len(ASSOC_MARKER):].strip()
    if line.startswith(EFFECT_MARKER):
        return _BINDING_EFFECT, line[len(EFFECT_MARKER):].strip()
    return None


def parse_item_template(text: str) -> ItemSchemaNode:
    """按行解析物品模板，返回 title 为空的虚拟根（根级字段 parent 为 None）。"""
    root = ItemSchemaNode(level=0, title="")
    stack: list[ItemSchemaNode] = [root]

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue

        match = HEADING_PATTERN.match(line)
        if match:
            level = len(match.group(1))
            title = normalize_title_label(match.group(2))
            if not title:
                raise ItemCompileError(f"第 {line_no} 行标题为空")

            while len(stack) > 1 and stack[-1].level >= level:
                stack.pop()
            parent_level = stack[-1].level
            if level != parent_level + 1:
                if parent_level == 0:
                    raise ItemCompileError(
                        f"第 {line_no} 行标题“{title}”层级错误：顶层标题必须以单个 # 开头"
                    )
                raise ItemCompileError(
                    f"第 {line_no} 行标题“{title}”层级跳跃："
                    f"缺少第 {parent_level + 1} 级标题"
                )

            node = ItemSchemaNode(level=level, title=title)
            stack[-1].children.append(node)
            stack.append(node)
            continue

        # 物品级独立标记行（如 <不消耗>）：归到虚拟根，不作为字段
        if line == NO_CONSUME_MARKER:
            if FLAG_NO_CONSUME not in root.flags:
                root.flags.append(FLAG_NO_CONSUME)
            continue

        continuation = _match_continuation(line)
        if continuation is not None:
            binding, expr = continuation
            marker = ASSOC_MARKER if binding == _BINDING_ASSOC else EFFECT_MARKER
            if not expr:
                raise ItemCompileError(f"第 {line_no} 行{marker}表达式为空")
            if not stack[-1].fields:
                raise ItemCompileError(
                    f"第 {line_no} 行的{marker}没有可归属的字段，应写在某个字段声明之后"
                )
            target = stack[-1].fields[-1]
            if target.binding != "none":
                raise ItemCompileError(
                    f"第 {line_no} 行字段“{target.label}”重复指定绑定表达式"
                )
            target.binding = binding
            target.expr = expr
            target.explicit_type = target.value_type if target.explicit_type else None
            continue

        try:
            declared = parse_item_field(line)
        except ItemCompileError as e:
            raise ItemCompileError(f"第 {line_no} 行 {e}") from e
        stack[-1].fields.append(declared)

    return root


def _infer_or_raise(ast, index: RefTemplateIndex, label: str) -> str:
    """复用状态表的类型推导，把其编译异常转换为物品异常。"""
    try:
        return _infer_type(ast, index, label)
    except StatusCompileError as e:
        raise ItemCompileError(str(e)) from e


def _compile_field(decl: ItemFieldDecl, index: RefTemplateIndex) -> CompiledField:
    """解析表达式、校验引用与类型，产出可入库字段（effect 不执行）。"""
    if decl.binding == "none":
        return CompiledField(
            label=decl.label,
            value_type=decl.value_type,
            bind_type="none",
            bind_expr=None,
            bind_ast=None,
        )

    try:
        ast = calc_parse(decl.expr)
    except CalcParseError as e:
        raise ItemCompileError(
            f"字段“{decl.label}”表达式语法错误：{e}"
        ) from e

    inferred = _infer_or_raise(ast, index, decl.label)

    if decl.binding == _BINDING_ASSOC:
        bind_type = "direct" if isinstance(ast, RefNode) else "computed"
        if decl.explicit_type is not None and decl.explicit_type != inferred:
            raise ItemCompileError(
                f"字段“{decl.label}”声明类型为 {decl.explicit_type}，"
                f"但表达式推导结果为 {inferred}，请核对"
            )
        return CompiledField(
            label=decl.label,
            value_type=inferred,
            bind_type=bind_type,
            bind_expr=decl.expr,
            bind_ast=dump_ast(ast),
        )

    # effect：目标/结果必须是数值；str 单引用不会在算术推导中报错，需显式拦截
    if inferred == "str":
        raise ItemCompileError(
            f"影响字段“{decl.label}”只能作用于 int/float 数值字段，"
            "不能引用或计算文本（str）字段"
        )
    if decl.explicit_type is not None and decl.explicit_type != inferred:
        raise ItemCompileError(
            f"字段“{decl.label}”声明类型为 {decl.explicit_type}，"
            f"但影响表达式推导结果为 {inferred}，请核对"
        )

    return CompiledField(
        label=decl.label,
        value_type=inferred,
        bind_type=EFFECT_BIND_TYPE,
        bind_expr=decl.expr,
        bind_ast=dump_ast(ast),
    )


def compile_item_template(text: str, ref_templates: dict) -> CompiledNode:
    """预编译入口：解析物品模板并校验全部引用，返回可入库虚拟根。"""
    schema = parse_item_template(text)
    index = RefTemplateIndex(ref_templates)

    def compile_node(node: ItemSchemaNode) -> CompiledNode:
        compiled_fields = [_compile_field(decl, index) for decl in node.fields]
        return CompiledNode(
            title=node.title,
            fields=compiled_fields,
            children=[compile_node(child) for child in node.children],
            flags=tuple(node.flags),
        )

    return compile_node(schema)


def parse_replace_request(raw_text: str) -> tuple[str, str]:
    """解析 ``/修改物品`` 的整段覆盖请求，返回 (物品名, 完整新定义)。

    物品结构高度自由、不做字段级寻址：物品名取第一行首个空白之前的 token
    （物品名不含空格），第一行剩余内容及其后所有行作为新模板。旧的
    ``物品名>>路径>字段 新声明`` 写法会被明确拒绝并提示改用整段覆盖。
    """
    text = (raw_text or "").strip()
    if not text:
        raise ItemCompileError(
            "格式：/修改物品 物品名，换行后粘贴该物品的完整新定义（整体覆盖）"
        )

    if "<<" in text:
        raise ItemCompileError("修改物品一次只覆盖一个物品，不支持 << 批量")

    first_line, _, rest = text.partition("\n")
    first_line = first_line.strip()
    name, _, inline = first_line.partition(" ")
    name = name.strip()

    if ">>" in first_line or (not name and ">" in first_line):
        raise ItemCompileError(
            "修改物品已改为整段覆盖：直接写“物品名”，换行粘贴完整定义即可，"
            "不再使用 物品名>>路径>字段 的字段级写法"
        )
    if not name:
        raise ItemCompileError("缺少要修改的物品名")

    parts: list[str] = []
    if inline.strip():
        parts.append(inline.strip())
    if rest.strip():
        parts.append(rest.strip())
    content = "\n".join(parts).strip()
    if not content:
        raise ItemCompileError(
            "请提供该物品的完整新定义；提交后会整体覆盖原有全部字段与标记"
        )
    return name, content


def compile_free_item(
    text: str, ref_templates: dict
) -> tuple[list[str], list["CompiledField"]]:
    """自由物品轻量编译：正文不做字段/类型/关联解析，只识别独立成行的特殊指令。

    - 整行恰为 ``<不消耗>``：加入物品级 flags；
    - 整行以 ``<影响>`` 开头：取标记后的表达式做 effect 预编译（校验引用目标
      与数值类型、序列化 AST），供背包 ``/使用物品`` 执行；
    - 其余所有行（``描述：…``、无冒号段落、行内提到的标记文字等）一律视为
      描述文本，不解析、不生成字段。

    描述原文由 repo 整体存入 raw_content，不经过本函数重组；本函数只返回
    (flags, effects)。
    """
    index = RefTemplateIndex(ref_templates)
    flags: list[str] = []
    effects: list[CompiledField] = []

    for line_no, raw_line in enumerate((text or "").splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue

        if line == NO_CONSUME_MARKER:
            if FLAG_NO_CONSUME not in flags:
                flags.append(FLAG_NO_CONSUME)
            continue

        if line.startswith(EFFECT_MARKER):
            expr = line[len(EFFECT_MARKER):].strip()
            if not expr:
                raise ItemCompileError(f"第 {line_no} 行 <影响> 表达式为空")
            decl = ItemFieldDecl(
                label=f"影响{len(effects) + 1}：",
                binding=_BINDING_EFFECT,
                expr=expr,
            )
            try:
                effects.append(_compile_field(decl, index))
            except ItemCompileError as e:
                raise ItemCompileError(f"第 {line_no} 行 {e}") from e

    return flags, effects


def split_item_segments(raw_text: str) -> list[tuple[str, str]]:
    """把 ``<<`` 分隔的批量新增文本切成 (物品名, 模板内容) 段。

    每段第一个非空行为物品名，其余行为模板内容；空段与无名段忽略。
    物品字段表达式只含 ``<关联>``/``<影响>`` 与四则运算，不会出现 ``<<``，
    因此 ``<<`` 可安全作为物品之间的分隔。
    """
    segments: list[tuple[str, str]] = []
    for chunk in (raw_text or "").split("<<"):
        lines = chunk.splitlines()
        first_idx = next(
            (i for i, line in enumerate(lines) if line.strip()), None
        )
        if first_idx is None:
            continue
        name = lines[first_idx].strip()
        content = "\n".join(lines[first_idx + 1:]).strip()
        if name:
            segments.append((name, content))
    return segments
