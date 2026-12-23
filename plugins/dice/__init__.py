import re

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent
from nonebot.params import CommandArg

from common import safe_send
from .engine import _format_number, eval_formula, ra, ww
from .errors import DiceError

rd_cmd = on_command("rd", aliases={"r"}, priority=5, block=True)
ww_plain_cmd = on_command("w", priority=5, block=True)
ww_quiet_cmd = on_command("ww", priority=5, block=True)
ww_verbose_cmd = on_command("www", priority=5, block=True)
ra_cmd = on_command("ra", priority=5, block=True)

WW_PATTERN = re.compile(r"^(\d+)(?:a(\d+))?(?:d(\d+))?(?:s(\d+))?$")


def _parse_ww_args(text: str) -> tuple[int, int, int, int]:
    match = WW_PATTERN.match(text)
    if not match:
        raise DiceError("格式错误，示例：5a9d10s7（a/d/s 均可省略）")
    count = int(match.group(1))
    again_line = int(match.group(2)) if match.group(2) else 10
    faces = int(match.group(3)) if match.group(3) else 10
    success_line = int(match.group(4)) if match.group(4) else 8
    return count, faces, success_line, again_line


@rd_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    expr = args.extract_plain_text().strip() or "1d100"
    try:
        value, rendered, dice_present = await eval_formula(expr)
    except DiceError as e:
        await safe_send(bot, event, f"❌ {e}")
        return
    if dice_present:
        text = f"🎲 {expr} = {rendered} = {_format_number(value)}"
    else:
        text = f"🎲 {expr} = {_format_number(value)}"
    await safe_send(bot, event, text)


@ww_plain_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    text = args.extract_plain_text().strip() or "1"
    try:
        count, faces, success_line, _ = _parse_ww_args(text)
        total, history = await ww(
            count, faces=faces, success_line=success_line, explode=False
        )
    except DiceError as e:
        await safe_send(bot, event, f"❌ {e}")
        return
    rolls = "，".join(map(str, history[0]))
    await safe_send(bot, event, f"🎲 你投掷了{{{rolls}}}\n成功数为:{total}")


@ww_quiet_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    text = args.extract_plain_text().strip() or "1"
    try:
        count, faces, success_line, again_line = _parse_ww_args(text)
        total, _ = await ww(
            count,
            faces=faces,
            success_line=success_line,
            again_line=again_line,
            explode=True,
        )
    except DiceError as e:
        await safe_send(bot, event, f"❌ {e}")
        return
    await safe_send(bot, event, f"🎲 成功数:{total}")


@ww_verbose_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    text = args.extract_plain_text().strip() or "1"
    try:
        count, faces, success_line, again_line = _parse_ww_args(text)
        total, history = await ww(
            count,
            faces=faces,
            success_line=success_line,
            again_line=again_line,
            explode=True,
        )
    except DiceError as e:
        await safe_send(bot, event, f"❌ {e}")
        return
    lines = [
        f"第{round_no}轮掷骰: [{', '.join(map(str, rolls))}]"
        for round_no, rolls in enumerate(history, start=1)
    ]
    lines.append(f"总成功数:{total}")
    await safe_send(bot, event, "🎲\n" + "\n".join(lines))


@ra_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    text = args.extract_plain_text().strip()
    try:
        rate = int(text) if text else 50
        value, success = await ra(rate)
    except ValueError:
        await safe_send(bot, event, "❌ 成功率必须为整数")
        return
    except DiceError as e:
        await safe_send(bot, event, f"❌ {e}")
        return
    verdict = "成功！！！" if success else "失败"
    await safe_send(bot, event, f"🎲 鉴定结果是{value}{verdict}")
