## 配置系统

配置读写全部经由 `kotonebot.app.profile.ProfileStore`（下称 store）。store 由应用入口
创建一次，然后显式注入：`Kaa`、`KaaSession`、`ConfigService` 以及各 UI controller
都通过构造参数拿到它。**不要**再引入模块级单例，否则多个 tab 的共享偏好缓存会互相覆盖。

两种配置类型，不要搞混：

**KaaSharedSettings** — 跨 profile 共享，存储在 `conf/_shared.json`
- 数据模型：`kaa/config/shared.py` → `KaaSharedSettings`（公共分节继承自
  `kotonebot.app.profile.SharedSettings`，kaa 只追加 `misc`）
- 读取：`store.read_shared()`
- 写入：`store.write_shared(shared)`
- QML 绑定用 `mutateSharedMisc()`（自动写入 `_shared.json`）

**KaaConfig (Profile)** — 每个 profile 独立，存储在 `conf/profiles/{名称}.json`
- 数据模型：`kaa/config/schema.py` → `KaaConfig`（继承 `kotonebot.app.profile.Profile`）
- 运行时访问：`conf()` （来自 `kaa_context`）
- QML 绑定用 `mutateConfig()`（自动写入 profile json）

**定时任务** — 存储在 `conf/_scheduler.json`，读写走 `kaa/config/scheduler.py` 的
`read_scheduler(store)` / `write_scheduler(store, config)`。

## 配置迁移系统

配置版本用于管理存量 config JSON 的向后兼容升级。迁移框架由
`kotonebot.app.profile` 提供，kaa 只负责定义步骤。

**版本号定义**（唯一来源）：
- `kaa/config/schema.py` → `CONFIG_VERSION_CODE`（新建 profile 的默认版本，同时也是
  迁移链的目标版本）

**迁移基础设施**（`kotonebot.app.profile`）：
- `MigrationStep` — 抽象基类，实现 `check_needed()` 和 `apply()`
- `MigrationChain` — 按序执行多个 `MigrationStep`
- `MigrationContext` — 提供 `root`（配置根目录）、`profiles`（本次启动时的档案文件列表）、
  `shared`（`_shared.json` 路径）与 `read()` / `write()` 原始 JSON 助手
- `MigrationMessage` — 记录每条迁移的文本说明，通过 `add_deferred_messages()` 延迟展示给 GUI

**迁移步骤**在 `kaa/config/migrations.py` 中实现，追加到 `migration_chain` 末尾。
档案步骤与共享偏好步骤共用同一条链。

**触发时机**：`ProfileStore` 首次读取（`read` / `read_shared` / `list`）时惰性执行一次，
结果通过 `get_deferred_messages()` 交给 GUI 展示。应用侧不再需要主动调用升级函数。
