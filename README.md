<div align="center">

# 🎲 WordGameServerRobot

**把 QQ 群变成一台低代码的文字游戏数据库**

房主定义字段 · 玩家用聊天填表 · 机器人负责校验、关联计算、审计与生命周期治理

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![NoneBot2](https://img.shields.io/badge/NoneBot2-2.5.0-5B8FF9)
![OneBot](https://img.shields.io/badge/OneBot-v11-2F9E44)
![SQLite](https://img.shields.io/badge/SQLite-3.x-003B57?logo=sqlite&logoColor=white)
![Plugins](https://img.shields.io/badge/plugins-20-FF6F61)
![Status](https://img.shields.io/badge/status-active-success)

</div>

---

## 📖 这是什么

跑一场文字游戏，最麻烦的从来不是剧情，而是**记录**：角色卡在腾讯文档、状态表在 Excel、背包在另一个表格、战斗站位画在截图上，规则一改，所有表都要重做一遍。

本项目把「数据结构定义权」交给房主：群主用几条指令定义一个模板，玩家用 `字段：值` 填卡，机器人在**写入前**做类型校验与关联预编译、在**读取时**做关联值重算。QQ 只是 I/O 终端，真正的产品形态是一个**多租户的低代码数据托管平台**，单个文游只是平台上的一个租户。

| 设计取向 | 具体含义 |
| --- | --- |
| **平台化** | 一个群 = 一个租户 = 一份独立 SQLite 库，群号即租户键 |
| **低代码** | 模板即 schema：`#` 标题定义层级，`int/float/str` 声明类型，`<关联>` 声明依赖 |
| **确定性** | 不走 AI 路线，规则求值结果可复现、可审计，不依赖模型输出 |
| **会话即 API** | 没有前端、没有 HTTP 接口，QQ 消息就是唯一的调用入口 |
| **数据自持** | 每群一个 `.db` 文件，可一键导出为 db 副本 + 8 张中文 CSV |

---

## ✨ 核心能力

| 能力 | 说明 | 实现位置 |
| --- | --- | --- |
| 🧱 **自定义模板** | 角色卡模板 / 状态表模板：`#` 层级树、禁止跳级、字段类型强校验 | `plugins/template_manager` `plugins/status_manager` |
| 🔗 **关联计算** | 状态表字段可 `<关联>` 角色卡字段，支持 `+ - * /` 与括号，保存前预编译为 AST | `plugins/robot_middleware/status_compiler.py` |
| 🪪 **角色卡** | 群内一人一卡、账号隔离、管理员可代建，长文本换行续写 | `plugins/card_manager` |
| 📊 **状态表实例** | `@目标` 解析、`表名>>路径>字段` 定位、类型转换、关联字段只读重算 | `plugins/state_manager` |
| 🎒 **物品与背包** | 物品模板或无模板自由解析、物品集概率抽取、`<影响>` 数值结算、`<不消耗>` 标记 | `plugins/{item,item_set,bag}_manager` |
| 🗺 **战斗图** | 二维坐标单位、标签、距离计算，matplotlib 直接出图 | `plugins/battle_manager` |
| 🃏 **卡片与集合** | 无模板的自由文本卡 + 集合多对多引用（线索、人物志、道具说明） | `plugins/{note_card,collection}_manager` |
| 💬 **私聊跨群** | `/切换群` 后私聊可读写指定群数据，普通成员受限白名单 | `common/binding.py` `plugins/robot_middleware/private_scope.py` |
| 👨‍👩‍👧 **父子群** | 子群不建库，通过父指针共用父群数据，权限取两侧管理员并集 | `common/group_relation.py` |
| 📦 **数据导出** | `/导出数据` 异步合成 zip（一致性 db 副本 + 8 张 CSV），每群每日一次 | `common/export/` |
| 🧾 **操作审计** | 事务提交后旁路写入 `audit_log`，只读查询不产生记录 | `common/audit.py` `common/db/manager.py` |
| 🌙 **自动治理** | 23 天未活跃警告、30 天删库退群、凌晨维护窗、过期审计/绑定清理 | `common/maintenance/` `plugins/maintenance_scheduler` |

---

## 🏗 架构

```mermaid
flowchart TB
    subgraph IO["接入层"]
        A["QQ 群聊 / 私聊"] --> B["SnowLuma<br/>OneBot v11 协议端<br/>正向 WS :3001"]
    end

    B --> C["bot.py<br/>NoneBot2 + FastAPI 驱动"]

    subgraph PIPE["消息管线 · preprocessor 顺序执行"]
        C --> D1["maintenance_gateway<br/>维护窗拦截 · 群活跃刷新"]
        D1 --> D2["audit_context<br/>建立审计上下文"]
        D2 --> D3["private_scope<br/>私聊 → 群数据域"]
        D3 --> D4["init_guard<br/>未初始化群守卫"]
    end

    subgraph PLUG["插件层 · plugins/（20 个）"]
        D4 --> E1["模板定义<br/>template / status"]
        D4 --> E2["数据实例<br/>card / state"]
        D4 --> E3["物品链路<br/>item / item_set / bag"]
        D4 --> E4["战棋与文本<br/>battle / note_card / collection"]
        D4 --> E5["群治理<br/>group_binding / group_relation"]
        D4 --> E6["支撑<br/>data_export / help_manager / dice"]
    end

    subgraph CORE["基础层 · common/"]
        E1 --> F1["解析器 / 编译器<br/>robot_middleware"]
        E2 --> F1
        E3 --> F1
        E4 --> F1
        F1 --> F2["Repository 抽象<br/>common/db/*_repo.py"]
        F2 --> F3["group_connection<br/>WAL · 事务 · 提交后审计"]
        E5 --> F4["scope / binding / permission<br/>数据域 · 绑定卡 · 三级角色"]
        E6 --> F5["export 子系统<br/>队列 + 线程池 + zip"]
        E6 --> F6["safe_send → send_queue<br/>FIFO 单 worker · 500ms 限速"]
    end

    subgraph STORE["存储层"]
        F3 --> G1[("data/groups/{group_id}.db<br/>每群一库 · WAL")]
        F4 --> G2[("data/global.db<br/>绑定卡 · 父子映射 · 群活跃")]
        F5 --> G3[("data/exports/<br/>临时归档")]
    end

    F7["APScheduler 05:30<br/>每日维护任务"] -.-> G1
    F7 -.-> G2
```

分层的意义在于**能力可替换而不影响业务**：`common/db/*_repo.py` 是唯一直接拼 SQL 的地方，全部数据入口都是 Repository；业务插件只调用 repo 与解析器，不关心存储是 SQLite 还是 PostgreSQL。

---

## 🔄 一条消息的完整生命周期

以 `/修改角色卡 属性>攻击 15` 为例：

1. **网关拦截** — `maintenance_gateway` 是全局 `run_preprocessor`：维护窗（05:00–06:00）内普通用户写入命令静默丢弃，超管只放行只读白名单；同时刷新群活跃时间（内存节流 10 分钟）。
2. **建立审计上下文** — `audit_context` 把「来源群、真实 QQ、命令名、原始消息全文」写入 `ContextVar`。注意来源群与数据库路由键是两个概念。
3. **解析数据域** — 群聊直接用 `event.group_id`；私聊由 `private_scope` 读绑定卡注入 `DataScope`，再由 `scope.data_group_id()` 经父子映射解析到父群库。
4. **初始化守卫** — 未 `/文游初始化` 的群被拦下，并给出初始化提示。
5. **解析与校验** — `card_parser` 拆出「卡名 `>>` 路径 `>` 字段 → 新值」，模板里查字段定义、做类型转换、按身份判断能否改他人卡。
6. **写入事务** — 进入 `group_connection(group_id)`：开 WAL、`foreign_keys=ON`、`busy_timeout=5000ms`；提交前比对 `conn.total_changes`，只有**确实产生写变更**才继续下一步。
7. **旁路审计** — 用独立连接在业务提交之后插一行 `audit_log`，审计失败只记日志，绝不回滚业务。
8. **排队发送** — 回复走 `safe_send`，进入全局 FIFO 队列，由唯一 worker 串行 `bot.send`，每条之后 `sleep(send_wait_time)`，从源头压住 QQ 风控。

---

## 📁 目录结构

```
WordGameServerRobot/
├── bot.py                        # 入口：nonebot.init → 注册 OneBot v11 → load_plugins
├── .env.example                  # 环境变量模板（.env 不入库）
├── requirements.txt
├── 指令使用手册.md                # 全量指令说明，/使用手册 直接发送该文件
├── config/
│   ├── robot_config.json         # send_wait_time、supported_game_types
│   ├── maintenance.json          # 维护窗、清理周期、生命周期阈值、保护群、只读白名单
│   └── robot_command_set/        # common.json / rpg.json / help.json：命令集、usage、帮助树
├── common/                       # 与业务无关的基础设施
│   ├── config.py                 # 配置读取、校验、缓存
│   ├── sender.py / send_queue.py  # safe_send 与全局限速队列
│   ├── file_sender.py            # 相对路径文件发送（群文件 / 私聊文件）
│   ├── permission.py             # 群主 / 管理员 / 成员三级 + 超管旁路
│   ├── group_roles.py            # 父子群管理员并集、OneBot 角色查询
│   ├── group_relation.py         # 父子映射缓存与路由
│   ├── scope.py                  # 来源群 / 数据域 ContextVar
│   ├── binding.py                # 私聊绑定卡缓存、TTL、节流落盘
│   ├── audit.py / activity.py    # 审计上下文、群活跃节流
│   ├── command_set.py            # 命令集加载与 usage 推导
│   ├── db/                       # schema DDL + Repository + 事务管理器
│   ├── export/                   # 摊平 / 抽取 / 合成 / 队列
│   └── maintenance/              # 时间窗、生命周期、文件清理、任务编排
└── plugins/                      # 20 个插件：每个目录就是一个能力域
    ├── template_manager/ status_manager/     # 模板定义
    ├── card_manager/ state_manager/          # 数据实例
    ├── item_manager/ item_set_manager/ bag_manager/
    ├── battle_manager/ note_card_manager/ collection_manager/
    ├── game_init/ group_binding/ group_relation/ group_roles
    ├── data_export/ help_manager/ manual_sender/ maintenance_scheduler/
    ├── dice/ echo/                           # 掷骰与链路验证
    └── robot_middleware/                     # 解析器、编译器与守卫（无 on_command）
```

`plugins/robot_middleware` 被刻意做成**不注册任何命令**的纯逻辑层：解析器与编译器不依赖 NoneBot 运行时，可以脱离机器人直接单测。

---

## 🗄 数据模型

### 群库 `data/groups/{group_id}.db`

| 表 | 作用 | 关键设计 |
| --- | --- | --- |
| `game` | 群→文游映射 | 群名、类型、状态、`last_export_at`（导出限频） |
| `entity_types` | 模板主体 | `kind` 区分角色卡 / 状态表 / 物品；`flags` 存 `["no_consume"]` 等标记；`raw_content` 保留自由解析原文 |
| `field_defs` | 模板字段树 | 邻接表（`parent_id`），`value_type` 声明类型，`bind_type/bind_expr/bind_ast` 存关联表达式与编译后的 AST |
| `records` | 角色卡与状态表实例 | `owner_hash = md5(QQ)` 独立列并建索引，业务表不存明文 QQ；`data` 为嵌套 JSON |
| `item_sets` / `item_set_items` | 物品集 | 集内同物品唯一（`UNIQUE(set_id, item_id)`） |
| `bags` | 背包 | 每人一行，`{"version":1,"items":{物品名:数量}}` |
| `battle_maps` | 战斗图 | 整图 JSON + `is_active` 表示当前激活图 |
| `note_cards` / `card_collections` / `card_collection_items` | 自由卡片与集合 | 多对多引用，删除时由 repo 显式清理关联行 |
| `audit_log` | 操作审计 | `group_id` 记**真实来源群**（私聊 `-1`），`created_at` 建范围索引供过期清理 |

### 全局库 `data/global.db`

| 表 | 作用 |
| --- | --- |
| `user_group_binding` | 私聊绑定卡（一人一行，含群名、身份、绑定时间、上次使用） |
| `group_parent` | 父子群指针（`child_group_id` 主键，仅存路由，不复制数据） |
| `group_activity` | 群活跃时间，以**父数据群**为主键，父子群统一刷新 |

**为什么要分两种库**：群库是租户数据，删群就整个删掉，物理隔离最干净；全局库放跨租户的路由信息（谁绑了哪个群、谁是哪个群的子群），否则退群清理要扫描所有群库。

---

## 🧠 模板 DSL

模板语法只有两条规则：`#` 开头是层级标题，`字段名：值类型` 是字段。层级必须连续、不能跳级，中英文冒号等价。

**角色卡模板**

```
# 基本信息
姓名：str
性别：str
# 属性
力量：int
攻击：int
```

**状态表模板**（`<关联>` 引用角色卡字段，玩家不可手填）

```
# 概览
姓名：<关联>标准卡>>姓名
力量：<关联>标准卡>>力量
# 计算
总攻击：int <关联>标准卡>>力量 + 标准卡>>攻击
浮动攻击：<关联>标准卡>>攻击 + 标准卡>>倍率
常量加成：<关联>标准卡>>攻击 * 2
```

**求值规则**：只有 `int/float` 能参与计算，文本参与计算直接拒绝；整数之间的除法按向下取整（`7/2 = 3`），任一操作数为浮点则按普通除法。模板保存前会预编译校验引用是否存在、运算是否合法，**校验不通过整个模板不入库**，并把编译结果序列化进 `bind_ast`，读取时不再重新解析。

**物品**支持有模板与无模板两种写法，无模板时只识别换行书写的标记：

```
/新增物品 治疗药水
效果：恢复 1d6 点生命
<影响>生命 + 1d6
<不消耗>
```

---

## ⌨️ 指令体系

指令声明全部落在 `config/robot_command_set/*.json`，不再散落硬编码；`help.json` 是一棵目录树，`/help` 支持 `>` `>>` 逐级下钻。

| 指令集 | 数量 | 范围 |
| --- | --- | --- |
| 公共指令 | 14 | 群聊 + 私聊；掷骰、`/ping`、`/文游初始化`、`/help`、`/使用手册`、`/切换群`、`/绑定父群` 等 |
| RPG 指令 | 58 | 需群已初始化；角色卡、状态表、物品、背包、战斗图、卡片与集合、数据导出 |
| 私聊白名单 | 27 | 普通成员在私聊可用的子集，管理员在私聊可用全部 |

几条代表性的体验设计：

- **二次确认**：删除类命令统一回「确认 / 取消」，非发起人确认会被拦截；确认监听器同样受维护窗约束。
- **路径定位**：`卡名 >> 目录 > 子目录 > 字段`，`@某人` 与 `群昵称/卡名` 都能作为目标，同名歧义时要求写完整路径。
- **代操作**：管理员可 `@某人` 代建角色卡、代改状态表，审计记录的是**发令的管理员**而不是目标玩家。
- **长文本**：字段值可以跨多行，只有命中模板字段名或新标题才开启下一个字段。

完整说明见 [指令使用手册.md](./指令使用手册.md)，或直接在群里发 `/使用手册` 让机器人把文件发给你。

---

## 🚀 快速开始

**1. 克隆与安装**

```bash
git clone https://github.com/1973217013/WordGameServerRobot.git
cd WordGameServerRobot

python -m venv .venv
# Windows
.venv\Scripts\activate
# Linux / macOS
source .venv/bin/activate

pip install -r requirements.txt
```

**2. 配置环境变量**

```bash
cp .env.example .env
```

编辑 `.env`：`ONEBOT_ACCESS_TOKEN` 与协议端配置保持一致，`SUPERUSERS` 填你自己的 QQ 号（超级账号在所有群视同群主）。

**3. 启动协议端**

任意 OneBot v11 实现均可（SnowLuma / NapCat 等），开启**正向 WebSocket** 并监听 `3001`，登录小号。若不匹配需同步修改 `.env` 的 `ONEBOT_WS_URLS`。

**4. 启动机器人**

```bash
python bot.py
```

日志出现 `Bot <QQ号> connected` 即链路正常。插件改动只需重启 Bot，协议端无需重启；驱动依赖已拆为 extras，必须装 `nonebot2[fastapi]`。

**5. 初始化第一个文游**

```
/文游初始化 rpg          # 群主操作，需回复「确认」
/新建角色卡模板 标准卡
# 基本信息
姓名：str
# 属性
力量：int
攻击：int
/新建角色卡 张三
# 基本信息
姓名：张三
# 属性
力量：18
攻击：12
```

---

## ⚙️ 配置说明

**`config/robot_config.json`**

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `send_wait_time` | `500` | 全局发送间隔（毫秒），队列在每条发送完成后等待 |
| `supported_game_types` | `["rpg"]` | 允许初始化的文游类型 |

**`config/maintenance.json`**

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `maintenance_window` | `05:00–06:00` | 维护窗，普通用户静默、超管仅只读 |
| `cleanup_time` | `05:30` | APScheduler 每日清理时刻（`Asia/Shanghai`） |
| `audit_retention_days` | `30` | 审计日志保留天数 |
| `binding_inactive_days` | `30` | 私聊绑定卡闲置清理 |
| `group_warn_days` / `group_delete_days` | `23` / `30` | 未活跃警告与删库退群阈值 |
| `export_residue_retention_hours` | `24` | 导出残留文件保留时长 |
| `activity_throttle_seconds` | `600` | 群活跃时间写盘节流 |
| `protected_groups` | 见文件 | 跳过警告、删库、退群的高级保护群 |
| `readonly_commands` | 见文件 | 维护窗内超管可用的只读命令白名单 |

---

## 🛠 值得一说的工程细节

- **全异步、阻塞下沉**：所有 sqlite3 调用与 CPU 求值都通过 `asyncio.to_thread` 下沉线程，事件循环只跑协程；`ContextVar` 会自动复制到线程上下文，repo 里仍能读到数据域。
- **发送限速而非重试**：队列有界（1000），积压到 80% 打警告，满了让入队协程等待形成背压；间隔放在 `bot.send` 完成**之后**，实际节奏 = API 耗时 + 固定间隔，API 变慢时不会叠加突发。
- **审计只记真实发生的写**：用 `total_changes` 差值判断本次事务是否有 DML，被守卫拦截、校验失败、回滚、纯查询都不会污染审计表。
- **导出必须走 backup API**：WAL 模式下最新提交可能还在 `-wal` 里，直接复制文件会丢数据；归档内含一致性 db 副本 + 8 张 `utf-8-sig` CSV（Excel 直接打开不乱码）。
- **导出队列三级控流**：命令协程只入队，合成跑独立 `ThreadPoolExecutor`，worker 槽位持有到**上传成功**才释放并清理临时文件；同群在途去重，进程内去重靠 `_active_groups`。
- **幂等迁移**：新增列全部收敛在 `ensure_group_schema()`，用 `PRAGMA table_info` 判断后 `ALTER TABLE`，新插件命令先迁移再查新列。
- **两个"群号"绝不能混用**：`ctx.group_id` 是消息来源（审计、成员列表），`data_group_id()` 是数据路由（库文件、业务数据）。混用会让私聊写操作被误记成"群里发生的事"，或把父群号传给本该查子群的 OneBot 接口。
- **父群活跃而非群活跃**：子群与未初始化群没有 `game` 行，生命周期判断统一读全局 `group_activity`，以父数据群为主键。

---

## 🗺 路线图

- [x] 模板 / 实例全套 RPG 数据链路
- [x] 私聊跨群绑定与父子群数据共享
- [x] 操作审计 + 每日自动清理 + 群生命周期治理
- [x] `/导出数据` 异步导出 zip + CSV
- [ ] `/操作记录` 审计查询命令
- [ ] 退群/被踢群库的二次扫描与归档策略
- [ ] Linux 部署固化：systemd service / timer 与上线检查清单
- [ ] 单字段与标题级查询（基于 `json_extract` 的路径子树）
- [ ] 枚举与范围约束等更强类型校验
- [ ] Repository 抽象之上迁移 PostgreSQL

---

## 📌 仓库说明

- 本仓库**不含任何运行数据**：群库、日志、导出产物、私聊绑定、`.env` 密钥均已在 `.gitignore` 中排除。
- 业务表只落 `md5(QQ)`，明文 QQ 仅出现在审计表（用于追责）与超管配置中。
- 仓库暂未附加开源许可证；如需二次分发或商用，请先联系作者。
