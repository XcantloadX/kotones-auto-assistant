# AGENTS.md

Kotones Auto Assistant (ksaa, 琴音小助手) — 《学园偶像大师》(学マス) 自动化脚本。

@docs\agent\bugsink-usage.md 修复 Bugsink 上的 issue 时阅读
@docs\agent\config.md 改动部分设计配置文件系统时需要阅读

## 全局约定
1. 用户或别的 Agent 可能同时修改或 review 你正在修改的文件。如果碰到了绝对不可以当做误更改还原。

## 目录结构速查

- `kaa/config/` — 配置模型 (shared, schema, manager, base_config, produce, migration, migrations)
- `kaa/tasks/` — 自动化任务（daily, produce, actions）
- `kaa/application/ui/qml/` — QML 页面和组件
- `kaa/application/ui/controllers/` — Qt 控制器 (tab_manager, run_controller, settings_controller, produce_controller)
- `kaa/application/ui/facade.py` — UI 与服务的桥梁
- `kaa/application/services/` — 服务层 (config, task, update, feedback)
- `kaa/game_data/` — 游戏数据管理 (updater, manifest, paths)
- `kaa/main/` — 入口 (cli, kaa, qml_app)

## 测试
一般情况，游戏脚本逻辑以及游戏画面识别相关代码无需编写单测。
除开以上两种场景以外的（例如 UI、配置、调度等）需要编写单测。

## 发版流程

版本号为日期递增式 `vYYYY.M.N`（N 为当月序号，如 `v2026.9.8`），`docs/CHANGELOG.md` 顶部小节在功能开发时先写好。

1. **bump**：只改两个文件各一行，改完后 `uv sync --extra dev`
   - `pyproject.toml` → `version = "vX.Y.Z"`（带 `v` 前缀）
   - `uv.lock` 中 `ksaa` 包条目 → `version = "X.Y.Z"`（不带 `v`）
2. **commit**：在 `release/vYYYY.M` 分支提交，信息格式 `chore: vX.Y.Z 更新`
3. **tag**：tag 名即版本号，指向 bump commit
   - `git tag kaa-vX.Y.Z`
4. **本地构建启动器（仅需要随 Release 分发启动器时）**：`just build-bootstrap`
   - zipapp 打 `bootstrap.pyz` + MSBuild 编译 `kaa-wrapper` 出 `kaa.exe`（需 VS2022 + C++ 构建工具）
   - 产物在 `dist/`：`bootstrap.pyz`、`kaa.exe`
   - 构建时间长（数分钟），走 tterminal 后台跑，不要直接读全量输出（wheel 日志刷屏），轮询状态即可
5. **push**：`git push origin release/vYYYY.M kaa-vX.Y.Z`
   - 推送 tag 触发 `.github/workflows/publish.yml`：生成 `kaa/metadata.py` 与资源代码 → 构建 wheel + sdist → 发布 PyPI（Trusted Publishing OIDC）→ 创建草稿 Release（附 wheel/sdist 与 `tools/release_notes.py` 生成的说明）
   - tag 与项目版本不一致时工作流直接失败；PyPI 项目需预先配置本仓库的 trusted publisher
   - 手动触发 `workflow_dispatch` 可只构建、只发 PyPI 或只建 Release
   - 本地完整构建仍可用 `just build`（= `just package` + `just build-bootstrap`）；前置为 `just` 已安装、Python 3.10 环境并 `uv sync --extra dev`