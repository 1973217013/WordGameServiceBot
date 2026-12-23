"""状态表命令的地址解析（纯函数，不依赖 NoneBot / 数据库）。

状态表寻址比角色卡多一层「表名」，并为管理员增加「目标用户」前缀：

- 普通用户（操作自己）：

  - ``字段路径``：省略表名，仅当自己只有一张状态表时可用（由插件校验）；
  - ``表名>>字段路径``：显式指定自己的某张状态表。

- 管理员操作他人：

  - ``@某人>>表名>>字段路径``（@ 由消息段提取，不占文本）；
  - ``群昵称或角色卡名>>表名>>字段路径``（纯文本三段式）。

字段路径内部仍用单 ``>`` 表示目录层级，如 ``属性>攻击``；``>>`` 只用于
分隔 用户 / 表名 / 字段路径。字段路径允许为空（删除整表场景）。
"""

from dataclasses import dataclass


class StateTargetError(ValueError):
    """地址解析错误，消息可直接回复用户。"""


@dataclass
class StateAddr:
    # self=操作自己；at=管理员经 @ 指定他人；text_user=管理员经文本指定他人
    scope: str
    user_text: str | None  # text_user 时的用户段（群昵称/角色卡名）
    table_name: str | None  # None 表示省略表名、由插件按唯一表自动选择
    field_path: str  # 可能为 ""（删除整表）


def parse_addr(addr: str, is_manager: bool, via_at: bool = False) -> StateAddr:
    """拆分命令地址。

    via_at 为 True 表示管理员已通过 @ 消息段指定目标，文本中不再有用户段，
    此时允许因 @ 被剔除而留下的前导 ``>>``。
    """
    raw_parts = addr.split(">>")

    if via_at:
        # @ 段被剔除后可能留下前导空段：">>表>>字段" -> ["", "表", "字段"]
        if raw_parts and raw_parts[0].strip() == "":
            raw_parts = raw_parts[1:]
        parts = [p.strip() for p in raw_parts]
        if len(parts) == 1:
            return StateAddr("at", None, None, parts[0])
        if len(parts) == 2:
            return StateAddr("at", None, parts[0], parts[1])
        raise StateTargetError(
            "@ 指定他人时格式为：@某人>>表名>>路径>字段，或 @某人>>路径>字段"
        )

    parts = [p.strip() for p in raw_parts]

    if len(parts) == 1:
        return StateAddr("self", None, None, parts[0])

    if len(parts) == 2:
        return StateAddr("self", None, parts[0], parts[1])

    if len(parts) == 3:
        if not is_manager:
            raise StateTargetError("你没有权限操作他人的状态表")
        user_text, table_name, field_path = parts
        if not user_text:
            raise StateTargetError("缺少要操作的目标用户（群昵称或角色卡名）")
        if not table_name:
            raise StateTargetError("缺少状态表名")
        return StateAddr("text_user", user_text, table_name, field_path)

    raise StateTargetError(
        "地址层级过多，正确格式：[表名>>]路径>字段；"
        "管理员操作他人：用户>>表名>>路径>字段"
    )


@dataclass
class ViewTarget:
    """「查看状态表」目标（只到表粒度，不定位字段）。"""

    scope: str  # self / at / text_user
    user_text: str | None
    table_name: str | None  # None 表示列表（未指定表）


def parse_view_target(
    text: str, is_manager: bool, via_at: bool = False
) -> ViewTarget:
    """解析查看命令的目标。

    查看只展示整张表，因此表表达式里即使误带 ``>>字段路径`` 也只取第一段表名：

    - 普通成员：``表名`` 或 ``表名>>字段...``（第一段为自己的表）；
    - 管理员文本：``用户>>表名``（``用户>>`` 表示查看该用户的表列表）；
    - @ 模式：``@某人 [表名]``，@ 已由消息段提取，文本不再含用户段。
    """
    t = (text or "").strip()

    if via_at:
        t = t.lstrip(">").strip()
        table = t.split(">>", 1)[0].strip() or None
        return ViewTarget("at", None, table)

    if ">>" in t:
        first, rest = t.split(">>", 1)
        first = first.strip()
        rest = rest.strip()

        if is_manager:
            if not first:
                raise StateTargetError("缺少要查看的目标用户（群昵称或角色卡名）")
            table = rest.split(">>", 1)[0].strip() or None
            return ViewTarget("text_user", first, table)

        # 普通成员：第一段是自己的表名，后续字段路径在整表视图中忽略
        return ViewTarget("self", None, first or None)

    return ViewTarget("self", None, t or None)
