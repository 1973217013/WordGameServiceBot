"""战斗图数据层：每图一行版本化 JSON，群内至多一张激活图。

存储结构见 ``schema.BATTLE_MAPS_TABLE``：

``{"version":1,"config":{"width":100,"height":100},
   "tokens":[{"id","name","x","y","tags":[]}]}``

访问模型（B 方案）：单位/标签/距离等操作只作用于群内当前激活图，
不支持 ``图名>>`` 前缀；要操作其他图需由管理员 ``/切换图``，或在查看时
显式带图名（只读、不改变激活态）。

权限：

- 建图所有成员可用，建图人即 owner；
- 单位的新增/移动/删除仅 owner 本人与管理员；
- 标签的新增/删除对所有成员开放；
- 删图仅 owner 本人与管理员（二次确认在插件层）；
- 切换激活图仅管理员（插件层拦截）。

本层只操作数据库与数值，不依赖 NoneBot。
"""

import asyncio
import json
import math
import sqlite3
import uuid
from datetime import datetime

from plugins.robot_middleware.battle_parser import format_num
from .manager import group_connection

BATTLE_DATA_VERSION = 1
MAX_TAGS_PER_TOKEN = 8
_COORD_EPS = 1e-9


class BattleError(Exception):
    """战斗图业务异常，消息可直接回复用户。"""


# ---------------------------------------------------------------------------
# 基础读写
# ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _empty_data(width: float, height: float) -> dict:
    return {
        "version": BATTLE_DATA_VERSION,
        "config": {"width": width, "height": height},
        "tokens": [],
    }


def _row_to_map(row) -> dict:
    data = json.loads(row["data"])
    config = data.get("config", {})
    return {
        "id": row["id"],
        "name": row["name"],
        "owner_hash": row["owner_hash"],
        "is_active": bool(row["is_active"]),
        "version": row["version"],
        "width": float(config.get("width", 0)),
        "height": float(config.get("height", 0)),
        "tokens": data.get("tokens", []),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "_data": data,
    }


def _get_by_name(conn, name: str):
    return conn.execute(
        "SELECT * FROM battle_maps WHERE name=?", (name,)
    ).fetchone()


def _get_active_row(conn):
    return conn.execute(
        "SELECT * FROM battle_maps WHERE is_active=1 ORDER BY id LIMIT 1"
    ).fetchone()


def _save_data(conn, map_id: int, data: dict) -> None:
    conn.execute(
        "UPDATE battle_maps SET data=?, version=version+1, updated_at=? WHERE id=?",
        (json.dumps(data, ensure_ascii=False), _now(), map_id),
    )


def _find_token(tokens: list[dict], name: str):
    for token in tokens:
        if token["name"] == name:
            return token
    return None


def _find_occupied(tokens: list[dict], x: float, y: float, exclude_id: str | None = None):
    for token in tokens:
        if token.get("id") == exclude_id:
            continue
        if abs(float(token["x"]) - x) <= _COORD_EPS and abs(float(token["y"]) - y) <= _COORD_EPS:
            return token
    return None


def _check_bounds(x: float, y: float, width: float, height: float) -> None:
    if not (0 <= x <= width and 0 <= y <= height):
        raise BattleError(
            f"坐标 ({format_num(x)},{format_num(y)}) 越界，"
            f"本图范围为 x:0~{format_num(width)}、y:0~{format_num(height)}"
        )


def _require_active_writable(conn, requester_hash: str, is_manager: bool):
    """取当前激活图并校验单位布局写权限，返回 (row, map_dict, data)。"""
    row = _get_active_row(conn)
    if row is None:
        raise BattleError("当前没有激活的战斗图，请先 /新建战斗图 或由管理员 /切换图")
    battle = _row_to_map(row)
    if not is_manager and battle["owner_hash"] != requester_hash:
        raise BattleError(
            f"仅战斗图“{battle['name']}”的创建者或管理员可以新增/移动/删除单位；"
            "标签所有成员都可添加或删除"
        )
    return row, battle, battle["_data"]


# ---------------------------------------------------------------------------
# 建图 / 列表 / 查看 / 切换
# ---------------------------------------------------------------------------

def _create_map_core(group_id, name, width, height, owner_hash) -> dict:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        if _get_by_name(conn, name) is not None:
            raise BattleError(f"战斗图“{name}”已存在，图名不可重复")

        # 新建即激活：清掉旧激活标记，新图成为当前图（B 方案）
        conn.execute("UPDATE battle_maps SET is_active=0")
        data = _empty_data(width, height)
        cursor = conn.execute(
            "INSERT INTO battle_maps "
            "(name, owner_hash, is_active, data, version, created_at, updated_at) "
            "VALUES (?, ?, 1, ?, ?, ?, ?)",
            (name, owner_hash, json.dumps(data, ensure_ascii=False),
             BATTLE_DATA_VERSION, _now(), _now()),
        )
        return {"id": cursor.lastrowid, "name": name, "width": width, "height": height}


def _list_maps_core(group_id) -> list[dict]:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM battle_maps ORDER BY id"
        ).fetchall()
        result = []
        for row in rows:
            battle = _row_to_map(row)
            result.append({
                "name": battle["name"],
                "owner_hash": battle["owner_hash"],
                "is_active": battle["is_active"],
                "width": battle["width"],
                "height": battle["height"],
                "token_count": len(battle["tokens"]),
            })
        return result


def _view_map_core(group_id, name: str | None) -> dict:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        if name:
            row = _get_by_name(conn, name)
            if row is None:
                raise BattleError(f"战斗图“{name}”不存在，可用 /战斗图列表 查看全部图")
        else:
            row = _get_active_row(conn)
            if row is None:
                raise BattleError("当前没有激活的战斗图，请先 /新建战斗图 或由管理员 /切换图")
        battle = _row_to_map(row)
        return {
            "name": battle["name"],
            "owner_hash": battle["owner_hash"],
            "is_active": battle["is_active"],
            "width": battle["width"],
            "height": battle["height"],
            "tokens": battle["tokens"],
        }


def _activate_map_core(group_id, name: str) -> dict:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        row = _get_by_name(conn, name)
        if row is None:
            raise BattleError(f"战斗图“{name}”不存在，可用 /战斗图列表 查看全部图")
        conn.execute("UPDATE battle_maps SET is_active=0")
        conn.execute("UPDATE battle_maps SET is_active=1 WHERE id=?", (row["id"],))
        return {"name": name}


# ---------------------------------------------------------------------------
# 删除战斗图（批量，owner + 管理员）
# ---------------------------------------------------------------------------

def _check_delete_permission(conn, names, requester_hash, is_manager) -> dict[str, dict]:
    rows = conn.execute(
        "SELECT * FROM battle_maps WHERE name IN (%s)"
        % ",".join("?" for _ in names),
        names,
    ).fetchall()
    found = {row["name"]: row for row in rows}

    missing = [n for n in names if n not in found]
    if missing:
        raise BattleError("以下战斗图不存在：" + "、".join(missing))

    for name in names:
        row = found[name]
        if not is_manager and row["owner_hash"] != requester_hash:
            raise BattleError(f"战斗图“{name}”不是你创建的，仅创建者或管理员可删除")
    return found


def _plan_delete_maps_core(group_id, names, requester_hash, is_manager) -> list[dict]:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        found = _check_delete_permission(conn, names, requester_hash, is_manager)
        plan = []
        for name in names:
            battle = _row_to_map(found[name])
            plan.append({"name": name, "token_count": len(battle["tokens"])})
        return plan


def _delete_maps_core(group_id, names, requester_hash, is_manager) -> dict:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        found = _check_delete_permission(conn, names, requester_hash, is_manager)
        deleted_active = any(bool(found[n]["is_active"]) for n in names)

        ids = [found[n]["id"] for n in names]
        conn.execute(
            "DELETE FROM battle_maps WHERE id IN (%s)"
            % ",".join("?" for _ in ids),
            ids,
        )
        # 激活标记唯一；若删的是激活图，其余图本就为 0，这里显式兜底清空。
        if deleted_active:
            conn.execute("UPDATE battle_maps SET is_active=0 WHERE is_active=1")

        return {"deleted": list(names), "deleted_active": deleted_active}


# ---------------------------------------------------------------------------
# 单位增 / 移 / 删（owner + 管理员）
# ---------------------------------------------------------------------------

def _add_token_core(group_id, name, x, y, requester_hash, is_manager) -> dict:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        row, battle, data = _require_active_writable(conn, requester_hash, is_manager)
        width, height = battle["width"], battle["height"]
        tokens = data["tokens"]

        _check_bounds(x, y, width, height)
        if _find_token(tokens, name) is not None:
            raise BattleError(f"本图已存在单位“{name}”，单位名不可重复")
        occupied = _find_occupied(tokens, x, y)
        if occupied is not None:
            raise BattleError(
                f"坐标 ({format_num(x)},{format_num(y)}) 已被“{occupied['name']}”占用，"
                "同一位置不能放置多个单位"
            )

        token = {
            "id": "t_" + uuid.uuid4().hex[:10],
            "name": name,
            "x": x,
            "y": y,
            "tags": [],
        }
        tokens.append(token)
        _save_data(conn, row["id"], data)
        return {"map": battle["name"], "name": name, "x": x, "y": y}


def _move_token_core(group_id, name, x, y, requester_hash, is_manager) -> dict:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        row, battle, data = _require_active_writable(conn, requester_hash, is_manager)
        width, height = battle["width"], battle["height"]
        tokens = data["tokens"]

        token = _find_token(tokens, name)
        if token is None:
            raise BattleError(f"本图不存在单位“{name}”")

        _check_bounds(x, y, width, height)
        occupied = _find_occupied(tokens, x, y, exclude_id=token.get("id"))
        if occupied is not None:
            raise BattleError(
                f"坐标 ({format_num(x)},{format_num(y)}) 已被“{occupied['name']}”占用"
            )

        token["x"], token["y"] = x, y
        _save_data(conn, row["id"], data)
        return {"map": battle["name"], "name": name, "x": x, "y": y}


def _remove_tokens_core(group_id, names, requester_hash, is_manager) -> dict:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        row, battle, data = _require_active_writable(conn, requester_hash, is_manager)
        tokens = data["tokens"]

        missing = [n for n in names if _find_token(tokens, n) is None]
        if missing:
            # 整批校验：任一单位不存在则全部不删（异常回滚）
            raise BattleError("以下单位不存在，本次未删除任何单位：" + "、".join(missing))

        remove_set = set(names)
        data["tokens"] = [t for t in tokens if t["name"] not in remove_set]
        _save_data(conn, row["id"], data)
        return {"map": battle["name"], "removed": list(names), "count": len(names)}


# ---------------------------------------------------------------------------
# 标签（全员可增删，批量幂等）
# ---------------------------------------------------------------------------

def _require_active_for_tags(conn):
    row = _get_active_row(conn)
    if row is None:
        raise BattleError("当前没有激活的战斗图，请先 /新建战斗图 或由管理员 /切换图")
    battle = _row_to_map(row)
    return row, battle, battle["_data"]


def _add_tags_core(group_id, entries) -> dict:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        row, battle, data = _require_active_for_tags(conn)
        tokens = data["tokens"]

        unit_names = list(dict.fromkeys(e.token for e in entries))
        missing_units = [n for n in unit_names if _find_token(tokens, n) is None]
        if missing_units:
            raise BattleError(
                "以下单位不存在，本次未添加任何标签：" + "、".join(missing_units)
            )

        added: list[tuple[str, str]] = []
        skipped: list[tuple[str, str]] = []
        for entry in entries:
            token = _find_token(tokens, entry.token)
            tags = token.setdefault("tags", [])
            if entry.tag in tags:
                skipped.append((entry.token, entry.tag))
                continue
            if len(tags) >= MAX_TAGS_PER_TOKEN:
                raise BattleError(
                    f"单位“{entry.token}”的标签已达上限 {MAX_TAGS_PER_TOKEN} 个，"
                    "请先删除部分标签"
                )
            tags.append(entry.tag)
            added.append((entry.token, entry.tag))

        if added:
            _save_data(conn, row["id"], data)
        return {"map": battle["name"], "added": added, "skipped": skipped}


def _remove_tags_core(group_id, entries) -> dict:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        row, battle, data = _require_active_for_tags(conn)
        tokens = data["tokens"]

        unit_names = list(dict.fromkeys(e.token for e in entries))
        missing_units = [n for n in unit_names if _find_token(tokens, n) is None]
        if missing_units:
            raise BattleError(
                "以下单位不存在，本次未删除任何标签：" + "、".join(missing_units)
            )

        removed = 0
        missing_tags = 0
        for entry in entries:
            token = _find_token(tokens, entry.token)
            tags = token.setdefault("tags", [])
            if entry.tag in tags:
                tags.remove(entry.tag)
                removed += 1
            else:
                missing_tags += 1

        if removed:
            _save_data(conn, row["id"], data)
        return {
            "map": battle["name"],
            "removed": removed,
            "missing_tags": missing_tags,
        }


# ---------------------------------------------------------------------------
# 距离（只读，欧氏）
# ---------------------------------------------------------------------------

def _distance_core(group_id, name_a: str, name_b: str) -> dict:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        row = _get_active_row(conn)
        if row is None:
            raise BattleError("当前没有激活的战斗图")
        battle = _row_to_map(row)
        tokens = battle["tokens"]

        a = _find_token(tokens, name_a)
        b = _find_token(tokens, name_b)
        missing = [n for n, t in ((name_a, a), (name_b, b)) if t is None]
        if missing:
            raise BattleError("本图找不到单位：" + "、".join(missing))

        dx = float(a["x"]) - float(b["x"])
        dy = float(a["y"]) - float(b["y"])
        distance = math.hypot(dx, dy)
        return {
            "map": battle["name"],
            "a": name_a,
            "b": name_b,
            "ax": float(a["x"]),
            "ay": float(a["y"]),
            "bx": float(b["x"]),
            "by": float(b["y"]),
            "distance": distance,
        }


# ---------------------------------------------------------------------------
# 异步接口
# ---------------------------------------------------------------------------

async def create_map(group_id, name, width, height, owner_hash) -> dict:
    return await asyncio.to_thread(
        _create_map_core, group_id, name, width, height, owner_hash
    )


async def list_maps(group_id) -> list[dict]:
    return await asyncio.to_thread(_list_maps_core, group_id)


async def view_map(group_id, name: str | None = None) -> dict:
    return await asyncio.to_thread(_view_map_core, group_id, name)


async def activate_map(group_id, name: str) -> dict:
    return await asyncio.to_thread(_activate_map_core, group_id, name)


async def plan_delete_maps(group_id, names, requester_hash, is_manager) -> list[dict]:
    return await asyncio.to_thread(
        _plan_delete_maps_core, group_id, names, requester_hash, is_manager
    )


async def delete_maps(group_id, names, requester_hash, is_manager) -> dict:
    return await asyncio.to_thread(
        _delete_maps_core, group_id, names, requester_hash, is_manager
    )


async def add_token(group_id, name, x, y, requester_hash, is_manager) -> dict:
    return await asyncio.to_thread(
        _add_token_core, group_id, name, x, y, requester_hash, is_manager
    )


async def move_token(group_id, name, x, y, requester_hash, is_manager) -> dict:
    return await asyncio.to_thread(
        _move_token_core, group_id, name, x, y, requester_hash, is_manager
    )


async def remove_tokens(group_id, names, requester_hash, is_manager) -> dict:
    return await asyncio.to_thread(
        _remove_tokens_core, group_id, names, requester_hash, is_manager
    )


async def add_tags(group_id, entries) -> dict:
    return await asyncio.to_thread(_add_tags_core, group_id, entries)


async def remove_tags(group_id, entries) -> dict:
    return await asyncio.to_thread(_remove_tags_core, group_id, entries)


async def distance(group_id, name_a, name_b) -> dict:
    return await asyncio.to_thread(_distance_core, group_id, name_a, name_b)
