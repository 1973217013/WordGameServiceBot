<div align="center">

<img src="./docs/assets/banner.jpg" alt="WordGameServerRobot" width="100%">

<h1>WordGameServerRobot</h1>

<p><b>把 QQ 群变成一台低代码的文字游戏数据库</b><br>
房主定义字段 · 玩家用聊天填表 · 机器人负责校验、关联计算、审计与治理</p>

<p>
<img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white&style=flat-square" alt="Python">
<img src="https://img.shields.io/badge/NoneBot2-2.5.0-4B7BEC?style=flat-square" alt="NoneBot2">
<img src="https://img.shields.io/badge/OneBot-v11-2ECC71?style=flat-square" alt="OneBot v11">
<img src="https://img.shields.io/badge/SQLite-WAL-0F4C81?logo=sqlite&logoColor=white&style=flat-square" alt="SQLite">
<img src="https://img.shields.io/badge/status-WIP-FF9F43?style=flat-square" alt="WIP">
</p>

</div>

> ### 🚧 正在开发更多功能
>
> 操作记录查询、退群 / 被踢群库归档、Linux 部署固化正在推进中，指令与数据结构仍可能调整。欢迎 star、issue 一起催更。

---

## 一个问题，一种解法

跑文字游戏最难的部分从来不是剧情，而是**记录**：角色卡在腾讯文档、状态表在 Excel、背包在另一张表、战斗站位画在截图上。规则一改，所有表推倒重做。

|  | 传统做法 | 这里 |
| :--- | :--- | :--- |
| **定义结构** | 手工画表，字段靠口头约定 | 群里发一条模板指令，schema 立即生效 |
| **填写数据** | 谁都能改，填错事后才发现 | 写入前校验字段、类型与关联表达式 |
| **权限** | 共享链接即权限 | 群主 / 管理员 / 成员三级，操作全部留痕 |
| **存档** | 复制粘贴，格式随缘 | 一键导出 zip：db 一致性副本 + 8 张中文 CSV |

一句话：**QQ 只是 I/O 终端，真正的产品是一个多租户的低代码数据托管平台，单个文游只是平台上的一个租户。**

不走 AI 路线——规则求值必须可复现、可审计，不能依赖模型输出。

## 核心能力

| | 能力 | 说明 |
| :-: | :--- | :--- |
| 🧱 | **自定义模板** | 角色卡 / 状态表模板：`#` 层级树、禁止跳级、字段类型强校验 |
| 🔗 | **关联计算** | 状态表字段 `<关联>` 角色卡字段，支持 `+ - * /` 与括号，保存前预编译为 AST |
| 🪪 | **角色卡** | 群内一人一卡、账号隔离（MD5）、管理员可代建、长文本换行续写 |
| 📊 | **状态表** | `@目标` 解析、`表名>>目录>字段` 定位、类型转换、关联字段只读重算 |
| 🎒 | **物品与背包** | 模板物品或无模板自由解析、物品集概率抽取、`<影响>` 结算、`<不消耗>` 标记 |
| 🗺 | **战斗图** | 二维坐标单位、标签、距离计算，matplotlib 直接出图 |
| 🃏 | **卡片与集合** | 无模板自由文本卡 + 集合多对多引用（线索、人物志、道具说明） |
| 💬 | **私聊跨群** | `/切换群` 后私聊读写指定群，普通成员受 27 条白名单约束 |
| 👨‍👩‍👧 | **父子群** | 子群不建库，父指针共用数据，权限取两侧管理员并集 |
| 📦 | **数据导出** | `/导出数据` 异步合成 zip，每群每日一次，发送成功才落限频 |
| 🧾 | **操作审计** | 事务提交后旁路写入，被拦截 / 校验失败 / 只读查询不产生记录 |
| 🌙 | **自动治理** | 23 天未活跃警告、30 天删库退群、凌晨维护窗、过期数据清理 |

## 架构

```mermaid
flowchart LR
    QQ(["QQ 群聊 / 私聊"]) --> SL["SnowLuma<br/>OneBot v11 协议端"]
    SL -->|"正向 WebSocket"| NB["NoneBot2<br/>bot.py"]

    subgraph BOT["机器人进程"]
        direction TB
        MW["中间件链<br/>维护窗 · 审计上下文 · 数据域 · 初始化守卫"]
        PL["20 个业务插件"]
        PR["解析器 / 编译器"]
        RP["Repository 层<br/>common/db"]
        SQ["发送队列<br/>FIFO · 500ms 限速"]
        EX["导出子系统<br/>队列 + 线程池"]
        MW --> PL --> PR --> RP
        PL --> SQ
        PL --> EX
    end

    NB --> MW
    SQ -->|"bot.send"| SL
    RP --> G1[("群库<br/>每群一个 .db · WAL")]
    RP --> G2[("全局库<br/>绑定卡 · 父子映射 · 活跃")]
    EX --> G1
```

分层的意义是**能力可替换而不影响业务**：`common/db/*_repo.py` 是唯一直接拼 SQL 的地方，业务插件只调用 repo 与解析器，存储从 SQLite 换到 PostgreSQL 时插件层无需改动。

## 一条命令走完全程

以 `/修改角色卡 属性>攻击 15` 为例：

1. **网关把关** — `maintenance_gateway` 是全局 preprocessor：维护窗内普通用户写操作静默丢弃，超管只放行只读白名单；顺手刷新群活跃时间。
2. **记录上下文** — `audit_context` 把来源群、真实 QQ、命令名、原始消息写入 `ContextVar`。
3. **解析数据域** — 群聊取 `event.group_id`；私聊由 `private_scope` 读绑定卡注入 `DataScope`，再经父子映射落到父群库。
4. **解析与校验** — `card_parser` 拆出「卡名 `>>` 路径 `>` 字段 → 新值」，查模板定义、做类型转换、按身份判断能否改他人卡。
5. **事务与审计** — 进入 `group_connection`：WAL、外键、`busy_timeout`；提交前比对 `total_changes`，**只有真正产生写变更**才用独立连接补一行 `audit_log`。
6. **限速发送** — 回复走 `safe_send` 进入全局 FIFO，单 worker 串行 `bot.send`，每条之后 `sleep(send_wait_time)`，从源头压住风控。

## 快速开始

```bash
git clone https://github.com/1973217013/QQWordGameServiceBot.git
cd QQWordGameServiceBot
python -m venv .venv && .venv\Scripts\activate   # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
cp config/maintenance.example.json config/maintenance.json   # 可选，不建则用内置默认值
```

编辑 `.env`：`ONEBOT_ACCESS_TOKEN` 与协议端一致，`SUPERUSERS` 填你自己的 QQ 号（超管在所有群视同群主）。

准备一个 OneBot v11 协议端（SnowLuma / NapCat 等），开**正向 WebSocket** 监听 `3001`，登录小号；然后：

```bash
python bot.py
```

日志出现 `Bot <QQ号> connected` 即链路正常。插件改动只需重启 Bot。

最后在群里初始化第一个文游：

```text
/文游初始化 rpg                    # 群主操作，回复「确认」
/新建角色卡模板 标准卡
# 属性
力量：int
攻击：int
/新建角色卡 张三
# 属性
力量：18
攻击：12
```

<details>
<summary><b>📖 指令体系（点开查看）</b></summary>

指令声明全部落在 `config/robot_command_set/*.json`，不散落硬编码；`help.json` 是一棵目录树，`/help` 支持 `>` `>>` 逐级下钻。

| 指令集 | 数量 | 范围 |
| :--- | :-: | :--- |
| 公共指令 | 14 | 群聊 + 私聊：掷骰、`/ping`、`/文游初始化`、`/help`、`/使用手册`、`/切换群`、`/绑定父群` 等 |
| RPG 指令 | 58 | 需群已初始化：角色卡、状态表、物品、背包、战斗图、卡片与集合、数据导出 |
| 私聊白名单 | 27 | 普通成员私聊可用子集，管理员私聊可用全部 |

几条体验设计：

- **二次确认**：删除类命令回「确认 / 取消」，非发起人确认被拦截，确认监听器同样受维护窗约束。
- **路径定位**：`卡名 >> 目录 > 字段`，`@某人` 与 `群昵称/卡名` 都可作为目标，同名歧义时要求完整路径。
- **代操作**：管理员可代建卡、代改表，审计记录的是**发令的管理员**而不是目标玩家。

完整说明见 [指令使用手册.md](./指令使用手册.md)，或在群里发 `/使用手册` 让机器人把文件发给你。

</details>

<details>
<summary><b>🗄 数据模型（点开查看）</b></summary>

**群库** `data/groups/{group_id}.db`

| 表 | 作用 | 关键设计 |
| :--- | :--- | :--- |
| `game` | 群 → 文游映射 | 群名、类型、状态、`last_export_at` 限频 |
| `entity_types` | 模板主体 | `kind` 区分角色卡 / 状态表 / 物品；`flags` 存 `["no_consume"]` |
| `field_defs` | 模板字段树 | 邻接表 + `value_type` + `bind_expr/bind_ast` |
| `records` | 卡片与状态表实例 | `owner_hash = md5(QQ)` 独立索引，`data` 为嵌套 JSON |
| `bags` | 背包 | 每人一行版本化 JSON |
| `battle_maps` | 战斗图 | 整图 JSON + `is_active` 标记当前图 |
| `item_sets` / `item_set_items` | 物品集 | 集内同物品唯一 |
| `note_cards` / `card_collections` / `card_collection_items` | 自由卡片与集合 | 多对多引用 |
| `audit_log` | 操作审计 | `group_id` 记真实来源群（私聊 `-1`），时间列建范围索引 |

**全局库** `data/global.db`

| 表 | 作用 |
| :--- | :--- |
| `user_group_binding` | 私聊绑定卡（一人一行，含身份快照与上次使用） |
| `group_parent` | 父子群指针，只存路由不复制数据 |
| `group_activity` | 群活跃时间，以父数据群为主键，父子群统一刷新 |

**为什么分两种库**：群库是租户数据，删群就整库删掉，物理隔离最干净；全局库放跨租户的路由信息，否则退群清理要扫遍所有群库。

</details>

<details>
<summary><b>🧠 模板 DSL（点开查看）</b></summary>

只有两条规则：`#` 开头是层级标题，`字段名：值类型` 是字段。层级必须连续、不能跳级，中英文冒号等价。

**角色卡模板**

```text
# 基本信息
姓名：str
# 属性
力量：int
攻击：int
```

**状态表模板**（`<关联>` 引用角色卡，玩家不可手填）

```text
# 计算
总攻击：int <关联>标准卡>>力量 + 标准卡>>攻击
浮动攻击：<关联>标准卡>>攻击 + 标准卡>>倍率
```

求值规则：只有 `int/float` 能参与计算；整数除法向下取整（`7/2 = 3`），含浮点则按普通除法。模板保存前预编译校验引用与运算，**不通过则整份模板不入库**，编译结果序列化进 `bind_ast`，读取时不再重新解析。

**物品**支持有模板与无模板两种写法，无模板时只识别换行书写的标记：

```text
/新增物品 治疗药水
效果：恢复 1d6 点生命
<影响>生命 + 1d6
<不消耗>
```

</details>

<details>
<summary><b>🛠 工程细节（点开查看）</b></summary>

- **全异步、阻塞下沉**：sqlite3 与 CPU 求值全部走 `asyncio.to_thread`；`ContextVar` 自动复制进线程，repo 里仍读得到数据域。
- **限速而非重试**：队列有界 1000，积压到 80% 告警，满了让入队协程等待形成背压；间隔放在 `bot.send` **完成之后**，API 变慢时不会叠加突发。
- **审计只记真实发生的写**：用 `total_changes` 差值判断是否有 DML，回滚与被拦截都不会污染审计表。
- **导出走 backup API**：WAL 下最新提交可能还在 `-wal` 里，直接复制文件会丢数据；CSV 用 `utf-8-sig`，Excel 打开不乱码。
- **三级控流**：命令协程只入队，合成跑独立线程池，worker 槽位持有到**上传成功**才释放并清理临时文件，同群在途去重。
- **幂等迁移**：新列全部收敛在 `ensure_group_schema()`，`PRAGMA table_info` 判断后 `ALTER TABLE`。
- **两个"群号"不许混用**：`ctx.group_id` 是来源（审计、成员列表），`data_group_id()` 是路由（库文件、业务数据）。
- **父群活跃而非群活跃**：子群与未初始化群没有 `game` 行，生命周期判断统一读全局 `group_activity`。

</details>

<details>
<summary><b>⚙️ 配置项（点开查看）</b></summary>

`.env`（从 `.env.example` 复制）

| 变量 | 默认 | 说明 |
| :--- | :-: | :--- |
| `DRIVER` | `~fastapi+~websockets` | NoneBot 驱动器组合 |
| `HOST` / `PORT` | `127.0.0.1` / `8111` | 机器人 HTTP 服务监听地址 |
| `LOG_LEVEL` | `SUCCESS` | 日志级别 |
| `ONEBOT_WS_URLS` | `["ws://127.0.0.1:3001/"]` | 协议端正向 WebSocket 地址 |
| `ONEBOT_ACCESS_TOKEN` | — | 与协议端一致的鉴权令牌 |
| `SUPERUSERS` | `[]` | **超级管理员** QQ 列表：在所有群视同群主，可用全部管理命令，改动后需重启 |

`config/robot_config.json`

| 键 | 默认 | 说明 |
| :--- | :-: | :--- |
| `send_wait_time` | `500` | 全局发送间隔（毫秒） |
| `supported_game_types` | `["rpg"]` | 允许初始化的文游类型 |

`config/maintenance.json`（本地配置，`.gitignore` 已排除；仓库只提供 `maintenance.example.json`）

| 键 | 默认 | 说明 |
| :--- | :-: | :--- |
| `maintenance_window` | `05:00–06:00` | 维护窗：普通用户静默，超管仅只读 |
| `cleanup_time` | `05:30` | 每日清理时刻（`Asia/Shanghai`） |
| `audit_retention_days` | `30` | 审计日志保留天数 |
| `binding_inactive_days` | `30` | 私聊绑定卡闲置清理 |
| `group_warn_days` / `group_delete_days` | `23` / `30` | 未活跃警告与删库退群阈值 |
| `export_residue_retention_hours` | `24` | 导出残留文件保留时长 |
| `activity_throttle_seconds` | `600` | 群活跃时间写盘节流 |
| `protected_groups` | `[]` | **保护群白名单**：跳过未活跃警告、删库与退群；填自己的群号，默认空 |
| `readonly_commands` | 见文件 | 维护窗内超管可用的只读白名单 |

> `maintenance.json` 不进版本库——里面的保护群号属于部署方私有信息。仓库提供的是 `maintenance.example.json`（`protected_groups` 为空），复制一份改成自己的群号即可；文件缺失时代码会回落到内置默认值，机器人照常启动。

</details>

## 说明

- 仓库内**没有任何运行数据**：群库、日志、导出产物、私聊绑定、`.env` 密钥均已排除，只保留 `.env.example` 占位模板。
- 含真实群号的 `config/maintenance.json` 同样不入库，仓库提供 `maintenance.example.json`；保护群清空时不会误删任何群，只是失去自动治理豁免。
- 业务表只落 `md5(QQ)`，明文 QQ 仅出现在审计表与超管配置中。
- 暂未附加开源许可证，二次分发或商用请先联系作者。

---

<div align="center">
<sub>如果这个项目对你有帮助，欢迎点个 ⭐ Star · 有问题直接提 Issue</sub>
</div>
