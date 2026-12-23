import asyncio
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from nonebot import logger

from common.audit import get_context, insert_audit
from common.config import PROJECT_ROOT
from .schema import (
    ALL_DDL,
    AUDIT_CREATED_INDEX,
    AUDIT_LOG_TABLE,
    BAGS_TABLE,
    BATTLE_MAPS_TABLE,
    CARD_COLLECTIONS_TABLE,
    CARD_COLLECTION_ITEMS_TABLE,
    ENTITY_TYPES_TABLE,
    FIELD_DEFS_TABLE,
    ITEM_SETS_TABLE,
    ITEM_SET_ITEMS_TABLE,
    NOTE_CARDS_TABLE,
    RECORDS_ENTITY_INDEX,
    RECORDS_OWNER_INDEX,
)

GROUPS_DIR = PROJECT_ROOT / "data" / "groups"


def get_db_path(group_id: int) -> Path:
    return GROUPS_DIR / f"{group_id}.db"


def is_initialized(group_id: int) -> bool:
    return get_db_path(group_id).exists()


def _write_audit_after_commit(db_group_id: int, ctx) -> None:
    """业务提交成功后，用独立连接旁路写审计；审计失败不影响已提交的业务。

    ``db_group_id`` 是数据库路由键（当前等于群号，父子群后可能是父数据域），
    仅用于定位库文件；审计行内的 ``group_id`` 由 ``insert_audit`` 写入
    ``ctx.group_id``（真实来源群，私聊 -1），二者不要混用。
    """
    audit_conn: sqlite3.Connection | None = None
    try:
        audit_conn = sqlite3.connect(get_db_path(db_group_id))
        audit_conn.execute("PRAGMA busy_timeout=5000")
        insert_audit(audit_conn, ctx)
        audit_conn.commit()
    except Exception:  # noqa: BLE001 - 审计仅为旁路日志，不能拖垮主流程
        logger.exception(
            "操作审计写入失败 db={} source_group={} action={}",
            db_group_id,
            ctx.group_id,
            ctx.action,
        )
    finally:
        if audit_conn is not None:
            audit_conn.close()


@contextmanager
def group_connection(group_id: int):
    conn = sqlite3.connect(get_db_path(group_id))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")

    changes_before = conn.total_changes
    changed = False
    try:
        yield conn
        # commit 前统计本连接 DML 行数：只读 SELECT 与 DDL 迁移均不计入。
        changed = conn.total_changes > changes_before
        conn.commit()
    finally:
        conn.close()

    # 仅在消息上下文中、事务成功提交且确有写变更时记录；
    # 异常会在 commit 前抛出并回滚，不会走到这里。
    if changed:
        ctx = get_context()
        if ctx is not None:
            # 此处 group_id 为库/数据域路由键；来源群以 ctx.group_id 为准。
            _write_audit_after_commit(group_id, ctx)


def _init_group_core(group_id: int, group_name: str, game_type: str) -> None:
    GROUPS_DIR.mkdir(parents=True, exist_ok=True)
    if get_db_path(group_id).exists():
        raise FileExistsError(f"group {group_id} already initialized")

    conn = sqlite3.connect(get_db_path(group_id))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        for ddl in ALL_DDL:
            conn.execute(ddl)
        conn.execute(
            "INSERT INTO game (group_id, group_name, game_type, status, created_at) "
            "VALUES (?, ?, ?, 'active', ?)",
            (group_id, group_name, game_type, datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()
    except Exception:
        conn.close()
        get_db_path(group_id).unlink(missing_ok=True)
        raise
    conn.close()


async def init_group(group_id: int, group_name: str, game_type: str) -> None:
    await asyncio.to_thread(_init_group_core, group_id, group_name, game_type)


def _delete_group_files_core(group_id: int) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        (GROUPS_DIR / f"{group_id}.db{suffix}").unlink(missing_ok=True)


async def delete_group_db(group_id: int) -> None:
    await asyncio.to_thread(_delete_group_files_core, group_id)


def _ensure_schema_core(group_id: int) -> None:
    """将旧版表结构迁移到当前 schema，全部幂等。"""
    with group_connection(group_id) as conn:
        # 旧版 field_defs 仅在空表时重建
        columns = [row[1] for row in conn.execute("PRAGMA table_info(field_defs)")]
        if "field_key" in columns:
            if conn.execute("SELECT COUNT(*) FROM field_defs").fetchone()[0] == 0:
                conn.execute("DROP TABLE field_defs")
                conn.execute("DROP TABLE entity_types")
                conn.execute(ENTITY_TYPES_TABLE)
                conn.execute(FIELD_DEFS_TABLE)

        # entity_types 补齐 kind 列（重建的新表已含此列），区分 card / status
        entity_cols = [row[1] for row in conn.execute("PRAGMA table_info(entity_types)")]
        if "kind" not in entity_cols:
            conn.execute(
                "ALTER TABLE entity_types ADD COLUMN kind "
                "TEXT NOT NULL DEFAULT 'card'"
            )

        # entity_types 补齐 flags 列（物品级标记，JSON 数组，如 ["no_consume"]）
        if "flags" not in entity_cols:
            conn.execute("ALTER TABLE entity_types ADD COLUMN flags TEXT")

        # entity_types 补齐 raw_content 列：自由描述物品保存原文；模板物品为 NULL
        if "raw_content" not in entity_cols:
            conn.execute("ALTER TABLE entity_types ADD COLUMN raw_content TEXT")

        # field_defs 补齐 value_type 列（重建的新表已含此列）
        field_cols = [row[1] for row in conn.execute("PRAGMA table_info(field_defs)")]
        if "value_type" not in field_cols:
            conn.execute(
                "ALTER TABLE field_defs ADD COLUMN value_type "
                "TEXT NOT NULL DEFAULT 'str'"
            )

        # field_defs 补齐关联绑定列：bind_type 标记 none/direct/computed，
        # bind_expr 存原始表达式给人看，bind_ast 存序列化 AST
        if "bind_type" not in field_cols:
            conn.execute(
                "ALTER TABLE field_defs ADD COLUMN bind_type "
                "TEXT NOT NULL DEFAULT 'none'"
            )
        if "bind_expr" not in field_cols:
            conn.execute("ALTER TABLE field_defs ADD COLUMN bind_expr TEXT")
        if "bind_ast" not in field_cols:
            conn.execute("ALTER TABLE field_defs ADD COLUMN bind_ast TEXT")

        # records 补齐 name / owner_hash 列并建索引
        record_cols = [row[1] for row in conn.execute("PRAGMA table_info(records)")]
        if "name" not in record_cols:
            conn.execute(
                "ALTER TABLE records ADD COLUMN name TEXT NOT NULL DEFAULT ''"
            )
        if "owner_hash" not in record_cols:
            conn.execute(
                "ALTER TABLE records ADD COLUMN owner_hash TEXT NOT NULL DEFAULT ''"
            )
        conn.execute(RECORDS_OWNER_INDEX)
        conn.execute(RECORDS_ENTITY_INDEX)

        # 物品集（纯名称集合）；新库已由 ALL_DDL 建立，此处保证旧库幂等升级
        conn.execute(ITEM_SETS_TABLE)
        conn.execute(ITEM_SET_ITEMS_TABLE)

        # 玩家背包（每用户一行版本化 JSON）
        conn.execute(BAGS_TABLE)

        # 战斗图（每图一行版本化 JSON，含当前激活标记）
        conn.execute(BATTLE_MAPS_TABLE)

        # 自由卡片与卡片集合（群公共文本卡 + 分组引用，幂等建表）
        conn.execute(NOTE_CARDS_TABLE)
        conn.execute(CARD_COLLECTIONS_TABLE)
        conn.execute(CARD_COLLECTION_ITEMS_TABLE)

        # 操作审计表：新库由 ALL_DDL 建立；旧库可能缺表或缺来源群列，幂等补齐。
        conn.execute(AUDIT_LOG_TABLE)
        audit_cols = [row[1] for row in conn.execute("PRAGMA table_info(audit_log)")]
        if "group_id" not in audit_cols:
            conn.execute(
                "ALTER TABLE audit_log ADD COLUMN group_id INTEGER NOT NULL DEFAULT -1"
            )
        conn.execute(AUDIT_CREATED_INDEX)

        # 数据导出限频：每群最近一次成功导出时间（毫秒 ISO），NULL 表示从未导出。
        game_cols = [row[1] for row in conn.execute("PRAGMA table_info(game)")]
        if "last_export_at" not in game_cols:
            conn.execute("ALTER TABLE game ADD COLUMN last_export_at TEXT")


async def ensure_group_schema(group_id: int) -> None:
    await asyncio.to_thread(_ensure_schema_core, group_id)


def _get_game_type_core(group_id: int) -> str:
    with group_connection(group_id) as conn:
        row = conn.execute(
            "SELECT game_type FROM game WHERE group_id=?", (group_id,)
        ).fetchone()
    if not row:
        raise ValueError(f"group {group_id} 缺少 game 记录")
    return row[0]


async def get_game_type(group_id: int) -> str:
    return await asyncio.to_thread(_get_game_type_core, group_id)
