GAME_TABLE = """
CREATE TABLE IF NOT EXISTS game (
    group_id INTEGER PRIMARY KEY,
    group_name TEXT NOT NULL,
    game_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    last_export_at TEXT
)
"""

ENTITY_TYPES_TABLE = """
CREATE TABLE IF NOT EXISTS entity_types (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type_key TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'card',
    flags TEXT,
    raw_content TEXT,
    created_at TEXT NOT NULL
)
"""

FIELD_DEFS_TABLE = """
CREATE TABLE IF NOT EXISTS field_defs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type_id INTEGER NOT NULL REFERENCES entity_types(id),
    parent_id INTEGER REFERENCES field_defs(id),
    label TEXT NOT NULL,
    field_type TEXT NOT NULL,
    value_type TEXT NOT NULL DEFAULT 'str',
    bind_type TEXT NOT NULL DEFAULT 'none',
    bind_expr TEXT,
    bind_ast TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0
)
"""

RECORDS_TABLE = """
CREATE TABLE IF NOT EXISTS records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type_id INTEGER NOT NULL REFERENCES entity_types(id),
    name TEXT NOT NULL,
    owner_hash TEXT NOT NULL,
    data TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    is_deleted INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

RECORDS_OWNER_INDEX = """
CREATE INDEX IF NOT EXISTS idx_records_owner ON records(owner_hash)
"""

RECORDS_ENTITY_INDEX = """
CREATE INDEX IF NOT EXISTS idx_records_entity ON records(entity_type_id)
"""

AUDIT_LOG_TABLE = """
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL DEFAULT -1,
    user_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    detail TEXT,
    created_at TEXT NOT NULL
)
"""

# 按时间清理过期日志（定时器 DELETE ... WHERE created_at < ?）时走范围索引。
AUDIT_CREATED_INDEX = """
CREATE INDEX IF NOT EXISTS idx_audit_created_at ON audit_log(created_at)
"""

# 物品集：纯名称集合（像文件夹），不含模板字段；集名群内唯一。
# 条目引用物品定义 entity_types(id)，集内同一物品唯一（不可重复添加）。
ITEM_SETS_TABLE = """
CREATE TABLE IF NOT EXISTS item_sets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
)
"""

ITEM_SET_ITEMS_TABLE = """
CREATE TABLE IF NOT EXISTS item_set_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    set_id INTEGER NOT NULL REFERENCES item_sets(id),
    item_id INTEGER NOT NULL REFERENCES entity_types(id),
    sort_order INTEGER NOT NULL DEFAULT 0,
    UNIQUE(set_id, item_id)
)
"""

# 玩家背包：每用户一行（owner_hash 唯一），data 为版本化 JSON。
# 结构 {"version":1,"items":{物品名: 数量}}；独立于 records，后续扩展
# 装备栏/多背包时可在 data 内加键或新增列，不影响角色卡/状态表。
BAGS_TABLE = """
CREATE TABLE IF NOT EXISTS bags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_hash TEXT NOT NULL UNIQUE,
    data TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

# 战斗图：一图一行，data 为版本化整图 JSON（config + tokens）。
# is_active 标记群内当前激活图，由代码保证至多一张为 1；owner_hash 为建图者。
BATTLE_MAPS_TABLE = """
CREATE TABLE IF NOT EXISTS battle_maps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    owner_hash TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 0,
    data TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

# 自由卡片：群公共的“卡名 + 多行正文”文本块（无模板字段），卡名群内唯一，
# owner_hash 为创建者；集合通过 card_collection_items 引用卡片。
NOTE_CARDS_TABLE = """
CREATE TABLE IF NOT EXISTS note_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    content TEXT NOT NULL,
    owner_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""

CARD_COLLECTIONS_TABLE = """
CREATE TABLE IF NOT EXISTS card_collections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    owner_hash TEXT NOT NULL,
    created_at TEXT NOT NULL
)
"""

# 集合-卡片多对多引用；UNIQUE 保证同一卡片在同一集合内不重复。
# 未配 ON DELETE CASCADE，删卡片/集合时由 repo 显式清理关联行。
CARD_COLLECTION_ITEMS_TABLE = """
CREATE TABLE IF NOT EXISTS card_collection_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    collection_id INTEGER NOT NULL REFERENCES card_collections(id),
    card_id INTEGER NOT NULL REFERENCES note_cards(id),
    sort_order INTEGER NOT NULL DEFAULT 0,
    UNIQUE(collection_id, card_id)
)
"""

ALL_DDL = [
    GAME_TABLE,
    ENTITY_TYPES_TABLE,
    FIELD_DEFS_TABLE,
    RECORDS_TABLE,
    RECORDS_OWNER_INDEX,
    RECORDS_ENTITY_INDEX,
    AUDIT_LOG_TABLE,
    AUDIT_CREATED_INDEX,
    ITEM_SETS_TABLE,
    ITEM_SET_ITEMS_TABLE,
    BAGS_TABLE,
    BATTLE_MAPS_TABLE,
    NOTE_CARDS_TABLE,
    CARD_COLLECTIONS_TABLE,
    CARD_COLLECTION_ITEMS_TABLE,
]
