"""/使用手册 公共命令：把项目内的指令使用手册作为 QQ 文件发送。

无需文游初始化，群聊 / 私聊均可用：命令已注册进 ``common.json``，
``init_guard`` 对公共命令直接放行。手册路径相对项目根，随项目一起部署即可。
"""

from nonebot import on_command
from nonebot.adapters.onebot.v11 import Bot, MessageEvent

from common import safe_send, send_local_file

# 相对项目根的手册路径；部署时保持文件名与位置不变即可。
MANUAL_FILE = "指令使用手册.md"

manual_cmd = on_command("使用手册", priority=5, block=True)


@manual_cmd.handle()
async def _(bot: Bot, event: MessageEvent):
    await safe_send(bot, event, "📖 正在发送指令使用手册文件…")

    ok = await send_local_file(bot, event, MANUAL_FILE)
    if not ok:
        await safe_send(
            bot,
            event,
            "❌ 手册文件发送失败，请联系维护者检查服务器上的手册文件或协议端文件上传能力",
        )
