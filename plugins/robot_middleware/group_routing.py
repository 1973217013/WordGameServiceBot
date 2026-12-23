"""群聊父子关系预热：在业务处理器前把来源群的父群映射放入路由缓存。

只处理群消息且不拦截任何命令；私聊的数据域由 ``private_scope`` 负责。
非命令消息（如“确认”）也会经过这里，保证二次确认监听器里的
``data_group_id`` 能解析到父群库。
"""

from nonebot.adapters import Event
from nonebot.adapters.onebot.v11 import GroupMessageEvent
from nonebot.message import run_preprocessor

from common.group_relation import warm


@run_preprocessor
async def group_relation_warmup(event: Event) -> None:
    if isinstance(event, GroupMessageEvent):
        await warm(event.group_id)
