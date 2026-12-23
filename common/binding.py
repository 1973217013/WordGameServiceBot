"""私聊群卡的内存缓存、角色动态校验与使用时间节流落盘。

设计取舍：

- **缓存**：读多写少，命中时连 sqlite 都不打开；写路径（``/切换群``、
  角色刷新、失效清卡）同步维护缓存，不存在脏读窗口。
- **角色**：卡片里的 ``is_admin`` 是快照。为了不把“已撤管”永久固化，
  每次**进入缓存**（未命中或超过 ``ROLE_TTL_SECONDS``）时回查一次群成员
  信息；已知边界——缓存有效期内被撤管，最多延迟一个 TTL 才生效，为省
  API 调用接受该偏差。
- **上次使用时间**：内存实时更新，距上次落盘不足
  ``TOUCH_INTERVAL_SECONDS`` 就不写库，避免私聊高频查询把全局库的热
  WAL 一直写起来；精度对定时清理足够。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from nonebot import logger

from common.db import binding_repo
from common.group_roles import effective_group_role

# 角色快照的有效期（秒）：过期后重新回查群成员身份。
ROLE_TTL_SECONDS = 300
# last_used_at 的最小落盘间隔（秒）。
TOUCH_INTERVAL_SECONDS = 60


@dataclass(frozen=True)
class BindingCard:
    user_id: int
    group_id: int
    group_name: str
    game_type: str
    is_admin: bool
    bound_at: str
    checked_at: str
    last_used_at: str

    @classmethod
    def from_row(cls, row: dict) -> "BindingCard":
        return cls(
            user_id=int(row["user_id"]),
            group_id=int(row["group_id"]),
            group_name=str(row.get("group_name") or ""),
            game_type=str(row.get("game_type") or ""),
            is_admin=bool(row.get("is_admin")),
            bound_at=str(row.get("bound_at") or ""),
            checked_at=str(row.get("checked_at") or ""),
            last_used_at=str(row.get("last_used_at") or ""),
        )


_cache: dict[int, BindingCard] = {}
_touch_mark: dict[int, datetime] = {}


def now_str() -> str:
    return datetime.now().isoformat(timespec="milliseconds")


def _parse_time(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def cached_card(user_id: int) -> BindingCard | None:
    return _cache.get(int(user_id))


def put_card(card: BindingCard) -> None:
    _cache[card.user_id] = card


def drop_card(user_id: int) -> None:
    _cache.pop(int(user_id), None)
    _touch_mark.pop(int(user_id), None)


def drop_group_cards(group_id: int) -> None:
    for user_id in [u for u, c in _cache.items() if c.group_id == int(group_id)]:
        drop_card(user_id)


def clear_cache() -> None:
    """仅供单测与热重载使用。"""
    _cache.clear()
    _touch_mark.clear()


async def get_card(user_id: int) -> BindingCard | None:
    """读卡片：内存优先，未命中回落全局库。"""
    card = _cache.get(int(user_id))
    if card is not None:
        return card

    row = await binding_repo.get_binding(user_id)
    if row is None:
        return None
    card = BindingCard.from_row(row)
    put_card(card)
    return card


def is_stale(card: BindingCard) -> bool:
    checked = _parse_time(card.checked_at)
    if checked is None:
        return True
    return (datetime.now() - checked).total_seconds() >= ROLE_TTL_SECONDS


async def refresh_role(bot, card: BindingCard) -> BindingCard | None:
    """回查群成员身份；查不到时返回 ``None``（不清卡，见下）。

    “退群”和“OneBot 临时不可用”在 API 层都是异常，无法可靠区分，因此这里
    只把 ``checked_at`` 推到当前时间避免每条命令都打 API，卡片保留；真正的
    失效（群库没了）由调用方按 ``is_initialized`` 判定后清卡。
    """
    try:
        info = await bot.get_group_member_info(
            group_id=card.group_id, user_id=card.user_id, no_cache=True
        )
    except Exception as exc:  # noqa: BLE001 - 群解散/退群/群号失效都落在这里
        logger.warning(
            "群卡角色刷新失败，本次按无权限处理 user={} group={}：{}",
            card.user_id,
            card.group_id,
            exc,
        )
        card = replace(card, checked_at=now_str())
        put_card(card)
        return None

    role = await effective_group_role(
        bot,
        card.group_id,
        card.user_id,
        source_role=str(info.get("role") or ""),
    )
    is_admin = role in ("owner", "admin")
    try:
        await binding_repo.update_role(card.user_id, is_admin)
    except Exception:  # noqa: BLE001 - 持久化失败不影响本次判断
        logger.exception("群卡角色快照写回失败 user={}", card.user_id)

    card = replace(card, is_admin=is_admin, checked_at=now_str())
    put_card(card)
    return card


async def bind(
    user_id: int,
    group_id: int,
    group_name: str,
    game_type: str,
    is_admin: bool,
) -> BindingCard:
    row = await binding_repo.upsert_binding(
        user_id, group_id, group_name, game_type, is_admin
    )
    card = BindingCard.from_row(row)
    put_card(card)
    _touch_mark[card.user_id] = datetime.now()
    return card


async def forget(user_id: int) -> None:
    drop_card(user_id)
    try:
        await binding_repo.delete_binding(user_id)
    except Exception:  # noqa: BLE001 - 清卡失败只影响下次仍会重试
        logger.exception("群卡删除失败 user={}", user_id)


async def forget_group(group_id: int) -> None:
    drop_group_cards(group_id)
    try:
        await binding_repo.drop_group_bindings(group_id)
    except Exception:  # noqa: BLE001
        logger.exception("按群清理群卡失败 group={}", group_id)


async def cleanup_inactive(
    retention_days: int,
    now: datetime | None = None,
) -> int:
    """删除超过保留期未使用的群卡，并同步失效进程内缓存。"""
    current = now or datetime.now()
    cutoff = (current - timedelta(days=retention_days)).isoformat(
        timespec="milliseconds"
    )
    try:
        user_ids = await binding_repo.delete_inactive_bindings(cutoff)
    except Exception:  # noqa: BLE001
        logger.exception("清理长期未使用群卡失败")
        return 0

    for user_id in user_ids:
        drop_card(user_id)
    return len(user_ids)


async def touch(card: BindingCard) -> BindingCard:
    """更新上次使用时间；落盘按间隔节流。"""
    card = replace(card, last_used_at=now_str())
    put_card(card)

    last_write = _touch_mark.get(card.user_id)
    if (
        last_write is not None
        and (datetime.now() - last_write).total_seconds() < TOUCH_INTERVAL_SECONDS
    ):
        return card

    _touch_mark[card.user_id] = datetime.now()
    try:
        await binding_repo.touch_binding(card.user_id, card.last_used_at)
    except Exception:  # noqa: BLE001 - 使用时间只是清理依据，失败不阻断命令
        logger.exception("群卡使用时间写入失败 user={}", card.user_id)
    return card
