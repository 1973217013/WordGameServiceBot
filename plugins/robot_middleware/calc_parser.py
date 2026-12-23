"""状态字段关联表达式解析中间件（纯语法，无随机、不碰数据）。

表达式叶子：
- 引用：``模板名>>字段路径``，字段路径用单 ``>`` 连接，
  如 ``标准卡>>属性>攻击：``；
- 常量：整数或小数，如 ``2``、``1.5``。

支持运算符 ``+ - * /`` 与括号，优先级 括号 > 乘除 > 加减，并支持一元正负号。
本模块只负责把表达式解析为 AST 并提供序列化；引用是否存在、类型是否合法
由 ``status_compiler`` 在预编译阶段校验，运行时再据 AST 代入真实值求值。
"""

import json
from dataclasses import dataclass

MAX_DEPTH = 20
MAX_TOKENS = 200

_OPS = set("+-*/()")
_STOP = _OPS | set(" \t\r\n")


class CalcParseError(ValueError):
    """表达式语法错误，消息可直接回复用户。"""


@dataclass
class RefNode:
    """字段引用：模板昵称 + 字段路径（保留用户原始写法，宽松匹配在编译期做）。"""

    template: str
    path: list[str]
    raw: str


@dataclass
class ConstNode:
    value: object  # int / float


@dataclass
class BinOpNode:
    op: str
    left: object
    right: object


def _read_number(text: str, i: int) -> tuple[tuple[str, object], int]:
    j = i
    dot_count = 0
    while j < len(text) and (text[j].isdigit() or text[j] == "."):
        if text[j] == ".":
            dot_count += 1
            if dot_count > 1:
                raise CalcParseError("数字中存在多个小数点")
        j += 1
    token_text = text[i:j]
    if token_text == ".":
        raise CalcParseError("无法识别的字符: .")
    if dot_count:
        return ("NUM", float(token_text)), j
    return ("NUM", int(token_text)), j


def _read_ref(text: str, i: int) -> tuple[tuple[str, object], int]:
    j = i
    while j < len(text) and text[j] not in _STOP:
        j += 1
    raw = text[i:j].strip()
    if ">>" not in raw:
        raise CalcParseError(
            f"引用“{raw}”缺少 >>，正确格式为 模板名>>字段路径"
        )
    template, _, path_part = raw.partition(">>")
    template = template.strip()
    path = [seg.strip() for seg in path_part.split(">") if seg.strip()]
    if not template:
        raise CalcParseError(f"引用“{raw}”缺少模板名")
    if not path:
        raise CalcParseError(f"引用“{raw}”缺少字段路径")
    return ("REF", RefNode(template, path, raw)), j


def tokenize(text: str) -> list[tuple[str, object]]:
    tokens: list[tuple[str, object]] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if ch.isdigit() or (
            ch == "." and i + 1 < len(text) and text[i + 1].isdigit()
        ):
            token, i = _read_number(text, i)
            tokens.append(token)
            continue
        if ch in _OPS:
            tokens.append(("OP", ch))
            i += 1
            continue
        token, i = _read_ref(text, i)
        tokens.append(token)
    if len(tokens) > MAX_TOKENS:
        raise CalcParseError("表达式过长，超出解析上限")
    return tokens


class Parser:
    """递归下降：expr 处理加减，term 处理乘除，factor 处理括号/一元号/叶子。"""

    def __init__(self, tokens: list[tuple[str, object]]):
        self.tokens = tokens
        self.pos = 0
        self.depth = 0

    @property
    def current(self) -> tuple[str, object] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def parse_expr(self) -> object:
        node = self.parse_term()
        while self.current in (("OP", "+"), ("OP", "-")):
            op = self.current[1]
            self.pos += 1
            node = BinOpNode(op, node, self.parse_term())
        return node

    def parse_term(self) -> object:
        node = self.parse_factor()
        while self.current in (("OP", "*"), ("OP", "/")):
            op = self.current[1]
            self.pos += 1
            node = BinOpNode(op, node, self.parse_factor())
        return node

    def parse_factor(self) -> object:
        tok = self.current
        if tok is None:
            raise CalcParseError("表达式不完整，意外结束")
        if tok == ("OP", "("):
            self.pos += 1
            self.depth += 1
            if self.depth > MAX_DEPTH:
                raise CalcParseError("括号嵌套过深")
            node = self.parse_expr()
            if self.current != ("OP", ")"):
                raise CalcParseError("括号未闭合")
            self.pos += 1
            self.depth -= 1
            return node
        if tok in (("OP", "+"), ("OP", "-")):
            op = tok[1]
            self.pos += 1
            operand = self.parse_factor()
            if op == "-":
                return BinOpNode("-", ConstNode(0), operand)
            return operand
        if tok[0] == "NUM":
            self.pos += 1
            return ConstNode(tok[1])
        if tok[0] == "REF":
            self.pos += 1
            return tok[1]
        raise CalcParseError("表达式中存在意外的符号")


def parse(text: str) -> object:
    parser = Parser(tokenize(text))
    node = parser.parse_expr()
    if parser.current is not None:
        raise CalcParseError("表达式无法完整解析")
    return node


def ast_to_dict(node: object) -> dict:
    if isinstance(node, RefNode):
        return {
            "t": "ref",
            "template": node.template,
            "path": node.path,
            "raw": node.raw,
        }
    if isinstance(node, ConstNode):
        return {"t": "const", "value": node.value}
    if isinstance(node, BinOpNode):
        return {
            "t": "binop",
            "op": node.op,
            "left": ast_to_dict(node.left),
            "right": ast_to_dict(node.right),
        }
    raise CalcParseError("未知 AST 节点，无法序列化")


def dict_to_ast(data: dict) -> object:
    kind = data.get("t")
    if kind == "ref":
        return RefNode(data["template"], data["path"], data["raw"])
    if kind == "const":
        return ConstNode(data["value"])
    if kind == "binop":
        return BinOpNode(
            data["op"], dict_to_ast(data["left"]), dict_to_ast(data["right"])
        )
    raise CalcParseError("未知 AST 节点，无法反序列化")


def dump_ast(node: object) -> str:
    """序列化为可入库的 JSON 字符串。"""
    return json.dumps(ast_to_dict(node), ensure_ascii=False)


def load_ast(payload: str) -> object:
    """从入库的 JSON 字符串还原 AST。"""
    return dict_to_ast(json.loads(payload))
