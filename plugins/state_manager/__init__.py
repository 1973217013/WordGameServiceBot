"""玩家状态表命令：新增/查看状态表，修改/新增/删除状态（字段值）。

命名约定：状态表模板是管理员定义的结构；状态表是玩家实例；状态指表内字段值。

寻址规则见 target_resolver：自己的表单表可省略表名，多表用 ``表名>>``；
管理员可用 ``@某人>>`` 或 ``群昵称/角色卡名>>表名>>`` 操作他人。
"""

import re

from nonebot import on_command, on_message
from nonebot.adapters.onebot.v11 import Bot, Message, MessageEvent
from nonebot.params import CommandArg

from common import safe_send
from common.db.manager import ensure_group_schema
from common.db.state_repo import (
    StateTableError,
    append_state_field,
    create_state_tables,
    delete_state_table,
    delete_state_values,
    get_state_detail,
    list_state_tables,
    update_state_field,
)
from common.permission import get_role, is_manager
from common.scope import current_group_id, data_group_id
from plugins.robot_middleware.group_user_resolver import (
    extract_at_and_text as _extract_at_and_text,
    owner_hash_of as _owner_hash,
    resolve_text_user as _resolve_text_user,
)
from plugins.robot_middleware.state_value_parser import StateValueParseError
from plugins.robot_middleware.state_target_parser import (
    StateAddr,
    StateTargetError,
    parse_addr,
    parse_view_target,
)


# 命令注册
create_tables_cmd = on_command("新增状态表", priority=5, block=True)
view_tables_cmd = on_command("查看状态表", priority=5, block=True)
update_state_cmd = on_command("修改状态", priority=5, block=True)
append_state_cmd = on_command("新增状态", priority=5, block=True)
delete_state_cmd = on_command("删除状态", priority=5, block=True)
delete_confirm_watcher = on_message(priority=4, block=False)

# group_id -> {user_id, owner_hash, table_name}
pending_table_delete: dict[int, dict] = {}


# ---------------------------------------------------------------------------
# 消息拆解辅助
# ---------------------------------------------------------------------------

def _split_addr_value(raw: str) -> tuple[str, str]:
    """第一行按首个空白拆成「地址」和「值开头」，其余行并入值（支持多行描述）。"""
    lines = raw.splitlines()
    if not lines:
        return "", ""

    first = lines[0]
    match = re.search(r"\s", first)
    if match:
        addr = first[: match.start()].strip()
        head = first[match.end():]
        value_lines = [head] + lines[1:]
    else:
        addr = first.strip()
        value_lines = lines[1:]

    return addr, "\n".join(value_lines).strip()


def _compact_path(addr: str) -> str:
    """规整单 > 两侧空格（连续 >> 不受影响）；只用于地址，不碰值正文。"""
    return re.sub(r"\s*>\s*", ">", addr).strip()


async def _ensure_table(
    group_id: int, owner_hash: str, table_name: str | None
) -> str:
    """未显式给表名时，按「仅一张表」自动选择；0 张或多张给出引导。"""
    if table_name:
        return table_name

    tables = await list_state_tables(group_id, owner_hash)
    if not tables:
        raise StateTableError("你还没有状态表，请先用 /新增状态表 创建")
    if len(tables) > 1:
        names = "、".join(t["name"] for t in tables)
        raise StateTableError(
            f"你有多个状态表（{names}），请用 表名>>字段路径 指定要操作的表"
        )
    return tables[0]["name"]


async def _resolve_owner_and_table(
    bot: Bot,
    event: MessageEvent,
    addr: StateAddr,
    at_qq: int | None,
    is_manager: bool,
) -> tuple[str, str]:
    """根据地址作用域确定目标 owner_hash 与最终表名。"""
    my_hash = _owner_hash(event.user_id)

    if addr.scope == "self":
        owner_hash = my_hash
    elif addr.scope == "at":
        # @ 他人的权限已在进入前校验；@ 自己时 owner 即本人
        if at_qq is not None and at_qq != event.user_id:
            owner_hash = _owner_hash(at_qq)
        else:
            owner_hash = my_hash
    else:  # text_user
        if not is_manager:
            raise StateTargetError("你没有权限操作他人的状态表")
        owner_hash = await _resolve_text_user(bot, event, addr.user_text or "")

    table_name = await _ensure_table(
        data_group_id(event), owner_hash, addr.table_name
    )
    return owner_hash, table_name


# ---------------------------------------------------------------------------
# 新增状态表（批量，按模板初始化 + 关联快照）
# ---------------------------------------------------------------------------

@create_tables_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    raw = args.extract_plain_text()
    names = [n for n in re.split(r"[\s,，]+", raw) if n]
    if not names:
        await safe_send(
            bot, event,
            "❌ 格式：/新增状态表 <状态表模板名>，多个可用换行、空格或逗号分隔",
        )
        return

    await ensure_group_schema(data_group_id(event))
    result = await create_state_tables(
        data_group_id(event), _owner_hash(event.user_id), names
    )

    lines = []
    if result["created"]:
        lines.append("✅ 已创建状态表：" + "、".join(result["created"]))
    for name, err in result["failed"]:
        lines.append(f"❌ “{name}”创建失败：{err}")
    await safe_send(bot, event, "\n".join(lines))


# ---------------------------------------------------------------------------
# 查看状态表
# ---------------------------------------------------------------------------

@view_tables_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    is_mgr = is_manager(await get_role(bot, event))
    at_qq, text = _extract_at_and_text(args)
    via_at = at_qq is not None

    if via_at and at_qq != event.user_id and not is_mgr:
        await safe_send(bot, event, "❌ 你无权查看他人的状态表")
        return

    my_hash = _owner_hash(event.user_id)
    try:
        target = parse_view_target(text, is_mgr, via_at=via_at)
        if target.scope == "self":
            owner_hash = my_hash
        elif target.scope == "at":
            owner_hash = (
                _owner_hash(at_qq)
                if at_qq is not None and at_qq != event.user_id
                else my_hash
            )
        else:  # text_user（仅管理员）
            if not is_mgr:
                raise StateTargetError("你没有权限查看他人的状态表")
            owner_hash = await _resolve_text_user(
                bot, event, target.user_text or ""
            )
        table_name = target.table_name
    except StateTargetError as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    try:
        if not table_name:
            tables = await list_state_tables(data_group_id(event), owner_hash)
            if not tables:
                await safe_send(bot, event, "当前没有状态表")
                return
            await safe_send(
                bot, event,
                "📋 状态表列表：\n" + "\n".join(f"· {t['name']}" for t in tables),
            )
            return

        title, lines = await get_state_detail(
            data_group_id(event), table_name, owner_hash
        )
        body = "\n".join(lines) if lines else "（空表）"
        await safe_send(bot, event, f"📋 {title}\n{body}")
    except StateTableError as e:
        await safe_send(bot, event, f"❌ {e}")


# ---------------------------------------------------------------------------
# 修改状态（整体覆盖标量字段）
# ---------------------------------------------------------------------------

@update_state_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    is_mgr = is_manager(await get_role(bot, event))
    at_qq, message_text = _extract_at_and_text(args)

    addr_text, value = _split_addr_value(message_text)
    addr_text = _compact_path(addr_text)
    if not addr_text:
        await safe_send(
            bot, event, "❌ 格式：/修改状态 [表名>>]路径>字段 新值"
        )
        return
    if not value:
        await safe_send(bot, event, "❌ 缺少新值，修改状态为整体覆盖")
        return

    via_at = at_qq is not None
    if via_at and at_qq != event.user_id and not is_mgr:
        await safe_send(bot, event, "❌ 你没有权限操作他人的状态表")
        return

    try:
        addr = parse_addr(addr_text, is_mgr, via_at=via_at)
        if not addr.field_path:
            raise StateTargetError("请指定要修改的字段路径")
        owner_hash, table_name = await _resolve_owner_and_table(
            bot, event, addr, at_qq, is_mgr
        )
        result = await update_state_field(
            data_group_id(event), owner_hash, table_name, addr.field_path, value
        )
    except (StateTableError, StateTargetError, StateValueParseError) as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await safe_send(
        bot, event,
        f"✅ 已修改状态表“{result['table']}”的 {result['field']}\n"
        f"新值：{result['value']}",
    )


# ---------------------------------------------------------------------------
# 新增状态（追加普通值 / [名]描述块，字段不存在则按 str 新建）
# ---------------------------------------------------------------------------

@append_state_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    is_mgr = is_manager(await get_role(bot, event))
    at_qq, message_text = _extract_at_and_text(args)

    addr_text, value = _split_addr_value(message_text)
    addr_text = _compact_path(addr_text)
    if not addr_text:
        await safe_send(
            bot, event,
            "❌ 格式：/新增状态 [表名>>]路径>字段 值，"
            "多条用 << 分隔，命名块用 [值名] 开头并换行写描述",
        )
        return
    if not value:
        await safe_send(bot, event, "❌ 缺少要新增的值")
        return

    via_at = at_qq is not None
    if via_at and at_qq != event.user_id and not is_mgr:
        await safe_send(bot, event, "❌ 你没有权限操作他人的状态表")
        return

    try:
        addr = parse_addr(addr_text, is_mgr, via_at=via_at)
        if not addr.field_path:
            raise StateTargetError("请指定要新增到的字段路径")
        owner_hash, table_name = await _resolve_owner_and_table(
            bot, event, addr, at_qq, is_mgr
        )
        result = await append_state_field(
            data_group_id(event), owner_hash, table_name, addr.field_path, value
        )
    except (StateTableError, StateTargetError, StateValueParseError) as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    await safe_send(
        bot, event,
        f"✅ 已向状态表“{result['table']}”的 {result['field']} 追加，"
        f"当前共 {result['count']} 项",
    )


# ---------------------------------------------------------------------------
# 删除状态（删值 / 清空字段 / 删整表）
# ---------------------------------------------------------------------------

@delete_state_cmd.handle()
async def _(bot: Bot, event: MessageEvent, args: Message = CommandArg()):
    await ensure_group_schema(data_group_id(event))
    is_mgr = is_manager(await get_role(bot, event))
    at_qq, message_text = _extract_at_and_text(args)

    addr_text, values_text = _split_addr_value(message_text)
    addr_text = _compact_path(addr_text)

    via_at = at_qq is not None
    if via_at and at_qq != event.user_id and not is_mgr:
        await safe_send(bot, event, "❌ 你没有权限操作他人的状态表")
        return

    try:
        addr = parse_addr(addr_text, is_mgr, via_at=via_at)
        owner_hash, table_name = await _resolve_owner_and_table(
            bot, event, addr, at_qq, is_mgr
        )

        # 无字段路径：删除整张状态表，需二次确认
        if not addr.field_path:
            pending_table_delete[data_group_id(event)] = {
                "user_id": event.user_id,
                "owner_hash": owner_hash,
                "table_name": table_name,
            }
            await safe_send(
                bot, event,
                f"⚠️ 确认删除整张状态表“{table_name}”？该表全部状态将丢失且不可恢复。\n"
                "请回复“确认”执行，回复“取消”放弃。",
            )
            return

        result = await delete_state_values(
            data_group_id(event), owner_hash, table_name,
            addr.field_path, values_text,
        )
    except (StateTableError, StateTargetError, StateValueParseError) as e:
        await safe_send(bot, event, f"❌ {e}")
        return

    if result["mode"] == "field":
        await safe_send(
            bot, event,
            f"✅ 已清空状态表“{result['table']}”的字段 {result['field']}",
        )
    else:
        await safe_send(
            bot, event,
            f"✅ 已从“{result['table']}”的 {result['field']} 删除 "
            f"{result['count']} 项",
        )


@delete_confirm_watcher.handle()
async def _(bot: Bot, event: MessageEvent):
    text = event.get_plaintext().strip()
    if text not in ("确认", "取消"):
        return

    gid = current_group_id(event)
    pending = pending_table_delete.get(gid) if gid is not None else None
    if not pending or pending["user_id"] != event.user_id:
        return

    pending_table_delete.pop(gid, None)
    if text == "取消":
        await safe_send(bot, event, "已取消，状态表未改动")
        return

    try:
        await delete_state_table(
            data_group_id(event), pending["owner_hash"], pending["table_name"]
        )
    except StateTableError as e:
        await safe_send(bot, event, f"❌ {e}")
        return
    await safe_send(
        bot, event, f"✅ 状态表“{pending['table_name']}”已删除"
    )
