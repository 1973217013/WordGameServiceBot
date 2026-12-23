import asyncio
import random

from .errors import DiceError
from .parser import BinOpNode, DiceNode, NumberNode, has_dice, parse

MAX_DICE_COUNT = 1000
MAX_FACES = 10000
MAX_WW_ROLLS = 10000


# ==================== 同步计算核心（纯 CPU，线程池执行） ====================

def _roll_dice(count: int, faces: int) -> list[int]:
    if count < 1:
        raise DiceError("骰子数量至少为 1")
    if count > MAX_DICE_COUNT:
        raise DiceError(f"骰子数量过多，单次上限 {MAX_DICE_COUNT}")
    if faces < 1:
        raise DiceError("骰子面数至少为 1")
    if faces > MAX_FACES:
        raise DiceError(f"骰子面数过多，上限 {MAX_FACES}")
    return [random.randint(1, faces) for _ in range(count)]


def _format_number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)


def _wrap_low_precedence(child: object, rendered: str) -> str:
    if isinstance(child, BinOpNode) and child.op in "+-":
        return f"({rendered})"
    return rendered


def _eval_node(node: object) -> tuple[float, str]:
    if isinstance(node, NumberNode):
        return node.value, str(node.value)

    if isinstance(node, DiceNode):
        rolls = _roll_dice(node.count, node.faces)
        total = sum(rolls)
        rendered = str(rolls[0]) if node.count == 1 else "(" + "+".join(map(str, rolls)) + ")"
        return total, rendered

    left_value, left_render = _eval_node(node.left)
    right_value, right_render = _eval_node(node.right)

    if node.op == "+":
        value = left_value + right_value
    elif node.op == "-":
        value = left_value - right_value
    elif node.op == "*":
        value = left_value * right_value
    else:
        if right_value == 0:
            raise DiceError("除数不能为 0")
        value = left_value / right_value

    rendered = (
        f"{_wrap_low_precedence(node.left, left_render)}"
        f"{node.op}"
        f"{_wrap_low_precedence(node.right, right_render)}"
    )
    return value, rendered


def _eval_formula_core(expr: str) -> tuple[float, str, bool]:
    node = parse(expr)
    value, rendered = _eval_node(node)
    return value, rendered, has_dice(node)


def _validate_ww(count: int, faces: int, success_line: int, again_line: int) -> None:
    if count == 0:
        raise DiceError("骰子数量不能为 0")
    if count < 0:
        raise DiceError("骰子数量不能为负数")
    if count > MAX_DICE_COUNT:
        raise DiceError(f"骰子数量超出上限，单次最多 {MAX_DICE_COUNT} 个")
    if faces == 0:
        raise DiceError("骰子面数不能为 0")
    if faces < 0:
        raise DiceError("骰子面数不能为负数")
    if faces > MAX_FACES:
        raise DiceError(f"骰子面数超出上限，最多 {MAX_FACES} 面")
    if success_line <= 0:
        raise DiceError("成功线不能小于 1")
    if success_line > faces:
        raise DiceError("成功线不能超过骰子面数")
    if again_line < 2:
        raise DiceError("加骰线不能小于 2")


def _ww_core(
    count: int,
    faces: int,
    success_line: int,
    again_line: int,
    explode: bool,
) -> tuple[int, list[list[int]]]:
    _validate_ww(count, faces, success_line, again_line)

    history: list[list[int]] = []
    total_success = 0
    pending = count
    total_rolled = 0

    while pending > 0:
        current = pending
        pending = 0
        rolls: list[int] = []
        for _ in range(current):
            if total_rolled >= MAX_WW_ROLLS:
                raise DiceError(f"加骰连锁次数超出上限 {MAX_WW_ROLLS}，已终止判定")
            value = random.randint(1, faces)
            total_rolled += 1
            rolls.append(value)
            if value >= success_line:
                total_success += 1
            if explode and value >= again_line:
                pending += 1
        history.append(rolls)
        if not explode:
            break

    return total_success, history


def _ra_core(success_rate: int) -> tuple[int, bool]:
    if success_rate < 0 or success_rate > 100:
        raise DiceError("成功率必须在 0 到 100 之间")
    value = random.randint(1, 100)
    return value, value <= success_rate


# ==================== 异步公开 API（重计算卸载到线程池，不阻塞事件循环） ====================

async def roll_dice(count: int, faces: int) -> list[int]:
    return await asyncio.to_thread(_roll_dice, count, faces)


async def eval_formula(expr: str) -> tuple[float, str, bool]:
    return await asyncio.to_thread(_eval_formula_core, expr)


async def ww(
    count: int,
    faces: int = 10,
    success_line: int = 8,
    again_line: int = 10,
    explode: bool = True,
) -> tuple[int, list[list[int]]]:
    return await asyncio.to_thread(
        _ww_core, count, faces, success_line, again_line, explode
    )


async def ra(success_rate: int) -> tuple[int, bool]:
    return await asyncio.to_thread(_ra_core, success_rate)
