"""自由卡片与卡片集合数据层。

两类都是无模板的简单群公共数据：

- ``note_cards``：卡名群内唯一，``content`` 为保留换行的整段正文，
  ``owner_hash`` 为创建者；
- ``card_collections`` / ``card_collection_items``：集合对卡片的分组引用，
  关系与“物品集 - 物品定义”同构，``UNIQUE(collection_id, card_id)`` 去重。

权限（插件层取角色后以 ``is_manager`` 传入）：

- 新建 / 查看：所有成员；
- 修改 / 删除卡片、新建 / 删除集合、向集合添加或移除卡片：创建者本人与管理员；
- 修改卡片整体覆盖正文，卡名不变、集合引用（按 card_id 关联）保留；
- 删除卡片会显式解除其全部集合引用；删除集合只删引用关系，不删卡片。

本层只操作数据库，不依赖 NoneBot；异步外壳统一用 ``asyncio.to_thread``。
"""

import asyncio
import sqlite3
from datetime import datetime

from .manager import group_connection


class NoteError(Exception):
    """卡片 / 集合业务异常，消息可直接回复用户。"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# 卡片
# ---------------------------------------------------------------------------

def _get_card_row(conn, name: str):
    return conn.execute(
        "SELECT * FROM note_cards WHERE name=?", (name,)
    ).fetchone()


def _create_card_core(group_id: int, name: str, content: str, owner_hash: str) -> dict:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        if _get_card_row(conn, name) is not None:
            raise NoteError(f"卡片“{name}”已存在（卡名群内不可重复）")
        conn.execute(
            "INSERT INTO note_cards (name, content, owner_hash, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (name, content, owner_hash, _now(), _now()),
        )
        return {"name": name}


def _list_cards_core(group_id: int) -> list[str]:
    with group_connection(group_id) as conn:
        rows = conn.execute("SELECT name FROM note_cards ORDER BY id").fetchall()
    return [row[0] for row in rows]


def _get_card_core(group_id: int, name: str) -> dict:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        row = _get_card_row(conn, name)
        if row is None:
            raise NoteError(f"卡片“{name}”不存在，可用 /查看卡片 查看全部卡片")
        return {
            "name": row["name"],
            "content": row["content"],
            "owner_hash": row["owner_hash"],
        }


def _check_cards(
    conn, names: list[str], requester_hash: str, is_manager: bool
) -> dict[str, sqlite3.Row]:
    rows = conn.execute(
        "SELECT * FROM note_cards WHERE name IN (%s)"
        % ",".join("?" for _ in names),
        names,
    ).fetchall()
    found = {row["name"]: row for row in rows}

    missing = [n for n in names if n not in found]
    if missing:
        raise NoteError("以下卡片不存在：" + "、".join(missing))

    if not is_manager:
        for name in names:
            if found[name]["owner_hash"] != requester_hash:
                raise NoteError(f"卡片“{name}”不是你创建的，仅创建者或管理员可删除")
    return found


def _require_writable_card(
    conn, name: str, requester_hash: str, is_manager: bool
) -> sqlite3.Row:
    """单张卡片的修改权限校验（创建者本人或管理员）。"""
    row = _get_card_row(conn, name)
    if row is None:
        raise NoteError(f"卡片“{name}”不存在，可用 /查看卡片 查看全部卡片")
    if not is_manager and row["owner_hash"] != requester_hash:
        raise NoteError(f"卡片“{name}”不是你创建的，仅创建者或管理员可修改")
    return row


def _update_card_core(
    group_id: int,
    name: str,
    content: str,
    requester_hash: str,
    is_manager: bool,
) -> dict:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        card = _require_writable_card(conn, name, requester_hash, is_manager)
        # 只覆盖正文：name/id 不变，card_collection_items 的引用自然保留。
        conn.execute(
            "UPDATE note_cards SET content=?, updated_at=? WHERE id=?",
            (content, _now(), card["id"]),
        )
        return {"name": name}


def _plan_delete_cards_core(
    group_id: int, names: list[str], requester_hash: str, is_manager: bool
) -> list[dict]:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        found = _check_cards(conn, names, requester_hash, is_manager)
        return [{"name": n, "content_len": len(found[n]["content"])} for n in names]


def _delete_cards_core(
    group_id: int, names: list[str], requester_hash: str, is_manager: bool
) -> dict:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        found = _check_cards(conn, names, requester_hash, is_manager)
        ids = [found[n]["id"] for n in names]
        placeholders = ",".join("?" for _ in ids)

        # 未配置外键级联：先解除集合引用，再删卡片本身。
        conn.execute(
            f"DELETE FROM card_collection_items WHERE card_id IN ({placeholders})",
            ids,
        )
        conn.execute(
            f"DELETE FROM note_cards WHERE id IN ({placeholders})", ids
        )
        return {"deleted": list(names)}


# ---------------------------------------------------------------------------
# 集合
# ---------------------------------------------------------------------------

def _get_collection_row(conn, name: str):
    return conn.execute(
        "SELECT * FROM card_collections WHERE name=?", (name,)
    ).fetchone()


def _require_writable_collection(
    conn, name: str, requester_hash: str, is_manager: bool
) -> sqlite3.Row:
    row = _get_collection_row(conn, name)
    if row is None:
        raise NoteError(f"集合“{name}”不存在，可用 /查看集合 查看全部集合")
    if not is_manager and row["owner_hash"] != requester_hash:
        raise NoteError(f"集合“{name}”不是你创建的，仅创建者或管理员可维护")
    return row


def _create_collection_core(group_id: int, name: str, owner_hash: str) -> dict:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        if _get_collection_row(conn, name) is not None:
            raise NoteError(f"集合“{name}”已存在（集合名群内不可重复）")
        conn.execute(
            "INSERT INTO card_collections (name, owner_hash, created_at) "
            "VALUES (?, ?, ?)",
            (name, owner_hash, _now()),
        )
        return {"name": name}


def _list_collections_core(group_id: int) -> list[dict]:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT c.name AS name, COUNT(i.card_id) AS card_count "
            "FROM card_collections c "
            "LEFT JOIN card_collection_items i ON i.collection_id = c.id "
            "GROUP BY c.id ORDER BY c.id"
        ).fetchall()
        return [{"name": r["name"], "card_count": r["card_count"]} for r in rows]


def _get_collection_detail_core(group_id: int, name: str) -> dict:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        coll = _get_collection_row(conn, name)
        if coll is None:
            raise NoteError(f"集合“{name}”不存在，可用 /查看集合 查看全部集合")
        rows = conn.execute(
            "SELECT nc.name AS card_name FROM card_collection_items ci "
            "JOIN note_cards nc ON nc.id = ci.card_id "
            "WHERE ci.collection_id=? ORDER BY ci.sort_order, ci.id",
            (coll["id"],),
        ).fetchall()
        return {"name": name, "cards": [r["card_name"] for r in rows]}


def _check_collections(
    conn, names: list[str], requester_hash: str, is_manager: bool
) -> dict[str, sqlite3.Row]:
    rows = conn.execute(
        "SELECT * FROM card_collections WHERE name IN (%s)"
        % ",".join("?" for _ in names),
        names,
    ).fetchall()
    found = {row["name"]: row for row in rows}

    missing = [n for n in names if n not in found]
    if missing:
        raise NoteError("以下集合不存在：" + "、".join(missing))

    if not is_manager:
        for name in names:
            if found[name]["owner_hash"] != requester_hash:
                raise NoteError(f"集合“{name}”不是你创建的，仅创建者或管理员可删除")
    return found


def _plan_delete_collections_core(
    group_id: int, names: list[str], requester_hash: str, is_manager: bool
) -> list[dict]:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        found = _check_collections(conn, names, requester_hash, is_manager)
        plan = []
        for name in names:
            count = conn.execute(
                "SELECT COUNT(*) FROM card_collection_items WHERE collection_id=?",
                (found[name]["id"],),
            ).fetchone()[0]
            plan.append({"name": name, "card_count": count})
        return plan


def _delete_collections_core(
    group_id: int, names: list[str], requester_hash: str, is_manager: bool
) -> dict:
    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        found = _check_collections(conn, names, requester_hash, is_manager)
        ids = [found[n]["id"] for n in names]
        placeholders = ",".join("?" for _ in ids)

        # 只删集合与引用关系，note_cards 正文保留。
        conn.execute(
            f"DELETE FROM card_collection_items WHERE collection_id IN ({placeholders})",
            ids,
        )
        conn.execute(
            f"DELETE FROM card_collections WHERE id IN ({placeholders})", ids
        )
        return {"deleted": list(names)}


def _add_cards_core(
    group_id: int,
    collection_name: str,
    card_names: list[str],
    requester_hash: str,
    is_manager: bool,
) -> dict:
    added: list[str] = []
    existed: list[str] = []
    failed: list[tuple[str, str]] = []

    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        collection = _require_writable_collection(
            conn, collection_name, requester_hash, is_manager
        )
        order = conn.execute(
            "SELECT COALESCE(MAX(sort_order), 0) FROM card_collection_items "
            "WHERE collection_id=?",
            (collection["id"],),
        ).fetchone()[0]

        for card_name in card_names:
            card = _get_card_row(conn, card_name)
            if card is None:
                failed.append((card_name, "卡片不存在，请先用 /新建卡片 创建"))
                continue

            dup = conn.execute(
                "SELECT 1 FROM card_collection_items "
                "WHERE collection_id=? AND card_id=?",
                (collection["id"], card["id"]),
            ).fetchone()
            if dup:
                existed.append(card_name)
                continue

            order += 1
            conn.execute(
                "INSERT INTO card_collection_items "
                "(collection_id, card_id, sort_order) VALUES (?, ?, ?)",
                (collection["id"], card["id"], order),
            )
            added.append(card_name)

    return {"added": added, "existed": existed, "failed": failed}


def _remove_cards_core(
    group_id: int,
    collection_name: str,
    card_names: list[str],
    requester_hash: str,
    is_manager: bool,
) -> dict:
    removed: list[str] = []
    missing: list[tuple[str, str]] = []

    with group_connection(group_id) as conn:
        conn.row_factory = sqlite3.Row
        collection = _require_writable_collection(
            conn, collection_name, requester_hash, is_manager
        )

        for card_name in card_names:
            # 只删集合与卡片的关联行，note_cards 正文保留。
            cursor = conn.execute(
                "DELETE FROM card_collection_items "
                "WHERE collection_id=? AND card_id=("
                "SELECT id FROM note_cards WHERE name=?)",
                (collection["id"], card_name),
            )
            if cursor.rowcount and cursor.rowcount > 0:
                removed.append(card_name)
            else:
                missing.append((card_name, "卡片不存在或不在该集合中"))

    return {"removed": removed, "missing": missing}


# ---------------------------------------------------------------------------
# 异步接口
# ---------------------------------------------------------------------------

async def create_card(group_id: int, name: str, content: str, owner_hash: str) -> dict:
    return await asyncio.to_thread(
        _create_card_core, group_id, name, content, owner_hash
    )


async def list_cards(group_id: int) -> list[str]:
    return await asyncio.to_thread(_list_cards_core, group_id)


async def get_card(group_id: int, name: str) -> dict:
    return await asyncio.to_thread(_get_card_core, group_id, name)


async def update_card(
    group_id: int, name: str, content: str, requester_hash: str, is_manager: bool
) -> dict:
    return await asyncio.to_thread(
        _update_card_core, group_id, name, content, requester_hash, is_manager
    )


async def plan_delete_cards(
    group_id: int, names: list[str], requester_hash: str, is_manager: bool
) -> list[dict]:
    return await asyncio.to_thread(
        _plan_delete_cards_core, group_id, names, requester_hash, is_manager
    )


async def delete_cards(
    group_id: int, names: list[str], requester_hash: str, is_manager: bool
) -> dict:
    return await asyncio.to_thread(
        _delete_cards_core, group_id, names, requester_hash, is_manager
    )


async def create_collection(group_id: int, name: str, owner_hash: str) -> dict:
    return await asyncio.to_thread(
        _create_collection_core, group_id, name, owner_hash
    )


async def list_collections(group_id: int) -> list[dict]:
    return await asyncio.to_thread(_list_collections_core, group_id)


async def get_collection_detail(group_id: int, name: str) -> dict:
    return await asyncio.to_thread(_get_collection_detail_core, group_id, name)


async def plan_delete_collections(
    group_id: int, names: list[str], requester_hash: str, is_manager: bool
) -> list[dict]:
    return await asyncio.to_thread(
        _plan_delete_collections_core, group_id, names, requester_hash, is_manager
    )


async def delete_collections(
    group_id: int, names: list[str], requester_hash: str, is_manager: bool
) -> dict:
    return await asyncio.to_thread(
        _delete_collections_core, group_id, names, requester_hash, is_manager
    )


async def add_cards(
    group_id: int,
    collection_name: str,
    card_names: list[str],
    requester_hash: str,
    is_manager: bool,
) -> dict:
    return await asyncio.to_thread(
        _add_cards_core,
        group_id,
        collection_name,
        card_names,
        requester_hash,
        is_manager,
    )


async def remove_cards(
    group_id: int,
    collection_name: str,
    card_names: list[str],
    requester_hash: str,
    is_manager: bool,
) -> dict:
    return await asyncio.to_thread(
        _remove_cards_core,
        group_id,
        collection_name,
        card_names,
        requester_hash,
        is_manager,
    )
