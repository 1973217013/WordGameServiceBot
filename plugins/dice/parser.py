from dataclasses import dataclass

from .errors import DiceError

MAX_DEPTH = 20
MAX_TOKENS = 200


@dataclass
class NumberNode:
    value: int


@dataclass
class DiceNode:
    count: int
    faces: int


@dataclass
class BinOpNode:
    op: str
    left: object
    right: object


def tokenize(text: str) -> list[tuple[str, object]]:
    tokens: list[tuple[str, object]] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if ch.isdigit():
            j = i
            while j < len(text) and text[j].isdigit():
                j += 1
            tokens.append(("NUM", int(text[i:j])))
            i = j
            continue
        if ch in "dD":
            tokens.append(("D", "d"))
            i += 1
            continue
        if ch in "+-*/()":
            tokens.append(("OP", ch))
            i += 1
            continue
        raise DiceError(f"无法识别的字符: {ch}")
    if len(tokens) > MAX_TOKENS:
        raise DiceError("公式过长，超出解析上限")
    return tokens


class Parser:
    """递归下降：expr 处理加减，term 处理乘除，factor 处理骰子/数字/括号。"""

    def __init__(self, tokens: list[tuple[str, object]]):
        self.tokens = tokens
        self.pos = 0
        self.depth = 0

    @property
    def current(self) -> tuple[str, object] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def parse_expr(self) -> object:
        node = self.parse_term()
        while self.current == ("OP", "+") or self.current == ("OP", "-"):
            op = self.current[1]
            self.pos += 1
            node = BinOpNode(op, node, self.parse_term())
        return node

    def parse_term(self) -> object:
        node = self.parse_factor()
        while self.current == ("OP", "*") or self.current == ("OP", "/"):
            op = self.current[1]
            self.pos += 1
            node = BinOpNode(op, node, self.parse_factor())
        return node

    def parse_factor(self) -> object:
        tok = self.current
        if tok is None:
            raise DiceError("公式不完整，意外结束")
        if tok == ("OP", "("):
            self.pos += 1
            self.depth += 1
            if self.depth > MAX_DEPTH:
                raise DiceError("括号嵌套过深")
            node = self.parse_expr()
            if self.current != ("OP", ")"):
                raise DiceError("括号未闭合")
            self.pos += 1
            self.depth -= 1
            return node
        if tok[0] == "D":
            self.pos += 1
            return DiceNode(1, self._maybe_number(6))
        if tok[0] == "NUM":
            self.pos += 1
            if self.current and self.current[0] == "D":
                self.pos += 1
                return DiceNode(tok[1], self._maybe_number(6))
            return NumberNode(tok[1])
        raise DiceError("公式中存在意外的符号")

    def _maybe_number(self, default: int) -> int:
        if self.current and self.current[0] == "NUM":
            value = self.current[1]
            self.pos += 1
            return value
        return default


def parse(text: str) -> object:
    parser = Parser(tokenize(text))
    node = parser.parse_expr()
    if parser.current is not None:
        raise DiceError("公式无法完整解析")
    return node


def has_dice(node: object) -> bool:
    if isinstance(node, DiceNode):
        return True
    if isinstance(node, BinOpNode):
        return has_dice(node.left) or has_dice(node.right)
    return False
