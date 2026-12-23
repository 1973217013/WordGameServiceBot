"""数据域路由：区分「消息来自哪里」与「这次操作该读哪个库」。

群聊里两者相同；私聊里必须靠用户绑定的群卡把操作指向某个群库，因此所有
业务插件不再直接读 ``event.group_id``，统一改用 :func:`data_group_id`：

- 群聊：上下文为空，返回 ``event.group_id``；
- 私聊：由 ``plugins.robot_middleware.private_scope`` 解析群卡后
  :func:`set_scope` 注入，这里从上下文取。

与审计上下文（``common.audit``）刻意分离：审计行记录**真实来源群**
（私聊记 ``-1``），而路由用的是绑定群；两者不能互换，否则私聊写操作会
被误记成“群里发生的事”。

父子群启用后，这里的上下文群号仍是**来源/选中群**；若它是子群，
:func:`data_group_id` 再通过全局映射解析到父群数据域。审计来源群不变。

``asyncio.to_thread`` 会复制 ``contextvars``，线程内的 repo 也能读到。
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass

from common.group_relation import cached_parent_id


class ScopeError(Exception):
    """当前会话没有可用的数据域（私聊未绑定群）。"""


@dataclass(frozen=True)
class DataScope:
    """一次私聊命令解析出的数据域。"""

    group_id: int
    game_type: str
    is_admin: bool


_scope: ContextVar[DataScope | None] = ContextVar("data_scope", default=None)


def set_scope(scope: DataScope):
    return _scope.set(scope)


def get_scope() -> DataScope | None:
    return _scope.get()


def reset_scope(token) -> None:
    _scope.reset(token)


def current_group_id(event) -> int | None:
    """当前消息的来源/选中群号；私聊未绑定时返回 ``None`` 而不抛异常。

    给“确认/取消”这类**非命令**监听器用：它们拿不到守卫的拦截保证，
    没有数据域时应当安静地跳过，而不是把异常抛到日志里。父子群场景下
    这里保留子群号，用于确认状态 key、群成员昵称解析和审计来源。
    """
    scope = _scope.get()
    if scope is not None:
        return scope.group_id

    group_id = getattr(event, "group_id", None)
    if group_id is None:
        return None
    return int(group_id)


def source_group_id(event) -> int | None:
    """来源群号的语义化别名；成员列表等 OneBot 接口应查来源群。"""
    return current_group_id(event)


def data_group_id(event) -> int:
    """这次操作应该落在哪个群库。

    群聊取事件群号，私聊取中间件注入的绑定群；若来源群绑定了父群，则
    进一步解析为父群号。私聊未绑定时抛 :class:`ScopeError`，由守卫拦截。
    """
    group_id = current_group_id(event)
    if group_id is None:
        raise ScopeError("当前会话未绑定数据群，请先 /切换群 <群号>")
    return cached_parent_id(group_id) or group_id
