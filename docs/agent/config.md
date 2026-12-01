## 配置系统

两种配置类型，不要搞混：

**SharedConfig** — 跨 profile 共享，存储在 `conf/_shared.json`
- 数据模型：`kaa/config/shared.py` → `SharedMiscConfig`
- 读取：`config_manager.read_shared()`
- 写入：`config_manager.write_shared(shared)`
- QML 绑定用 `mutateSharedMisc()`（自动写入 `_shared.json`）

**KaaConfig (Profile)** — 每个 profile 独立，存储在 `conf/profiles/{名称}.json`
- 数据模型：`kaa/config/schema.py` → `KaaConfig`
- 运行时访问：`conf()` （来自 `kaa_context`）
- QML 绑定用 `mutateConfig()`（自动写入 profile json）

## 配置迁移系统

配置版本用于管理存量 config JSON 的向后兼容升级。

**版本号定义**（两个地方必须一致）：
- `kaa/config/schema.py` → `CONFIG_VERSION_CODE`（新建 profile 的默认版本）
- `kaa/config/migrations.py` → `LATEST_VERSION`（迁移链的目标版本）

**迁移基础设施**（`kaa/config/migration.py`）：
- `MigrationStep` — 抽象基类，实现 `check_needed()` 和 `apply()`
- `MigrationChain` — 按序执行多个 `MigrationStep`
- `MigrationMessage` — 记录每条迁移的文本说明，通过 `add_deferred_messages()` 延迟展示给 GUI

**迁移步骤**在 `kaa/config/migrations.py` 中实现，追加到 `profile_migration_chain` 末尾。

**触发时机**：
1. 应用启动时 → `kaa/main/kaa.py` 的 `upgrade_config()` 主动调用
2. 首次读取 profile 时 → `kaa/config/manager.py` 的 `_ensure_migrated()` 惰性触发
