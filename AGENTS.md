# AGENTS.md
Kotones Auto Assistant (ksaa, 琴音小助手) — 《学园偶像大师》(学マス) 自动化脚本。

## 全局约定
- 本项目所有重构默认**破坏性重构**，无需考虑兼容性。所有改动均以最佳设计考虑，完全不需要考虑任何包袱。
- **禁止导出 `_` 开头的符号**：模块对外暴露的变量、常量、类、函数等符号一律不得以 `_` 命名；私有能力仍可共享，但必须用非 `_` 名字导出，破坏性改名、不留旧名别名。模块名/文件名、`__dunder__` 名字、以及模块内部自用且未被其他模块引用的 `_` 符号不受此限；跨包导入本身不禁止。
- **提交信息 Angular 规范**：`<type>(<scope>): <subject>` 一行简短；正文写行为差异与迁移写法。**不维护 CHANGELOG**
- 除非真的是 Any/object，否则类型标记不要用这两个。

## 全局文档规范
1. 除非用户要求，否则禁止新增、修改、删除任何文档。
2. ./docs/temp 是个例外，你可以随意在里面修改文档。
3. 编写任何文档时，文档标题内不得添加任何形式的序号。仅标题，其他地方（例如列表）除外。
4. 如果某个文档或者代码注释里引用的文件不存在，那就不存在。不要到处去找。除非用户让你找。

## 注释与 docstring 规则
除非用户要求，否则禁止私自新增、修改、删除任何注释。
如果因为代码改动导致注释需要更新，先问用户，用户确认要改再改。


## 单测约定

1. 编写单测前必须把用例设计呈现给用户确认，格式固定：按 A/B/C… 字母分节归类，用例用数字编号（跨节累增，不重置）。每条用例单独成条、不得把多条断言合在一条里，严格三段：`**编号. 名称？** — 期望：… — 用意：…`（名称写成可判定的问句式标题；期望写可验证的结果或异常；用意写该用例守护的约定）。呈现后必须等用户确认，用户确认后才能编写单测。
2. 任何对于已有单测的增删改，都必须先向用户请示且展示新的单测设计，严禁私自修改。
3. 如果用户请求的代码修改修改了行为，需要一并修改单测。对于修改已有用例，默认批准修改。对于新增用例，依旧遵循 2，必须请示用户是否修改。


## 发版流程

版本号为日期递增式 `vYYYY.M.N`（N 为当月序号，如 `v2026.9.8`），`docs/CHANGELOG.md` 顶部小节在功能开发时先写好。

1. **bump**：只改两个文件各一行，改完后 `uv sync`
   - `pyproject.toml` → `version = "vX.Y.Z"`（带 `v` 前缀）
   - `uv.lock` 中 `ksaa` 包条目 → `version = "X.Y.Z"`（不带 `v`）
2. **commit**：在 `release/vYYYY.M` 分支提交，信息格式 `chore: vX.Y.Z 更新`
3. **tag**：tag 名即版本号，指向 bump commit
   - `git tag vX.Y.Z`
4. **本地构建启动器（仅需要随 Release 分发启动器时）**：`just build-bootstrap`
   - zipapp 打 `bootstrap.pyz` + MSBuild 编译 `kaa-wrapper` 出 `kaa.exe`（需 VS2022 + C++ 构建工具）
   - 产物在 `dist/`：`bootstrap.pyz`、`kaa.exe`
   - 构建时间长（数分钟），走 tterminal 后台跑，不要直接读全量输出（wheel 日志刷屏），轮询状态即可
5. **push**：`git push origin release/vYYYY.M vX.Y.Z`
   - 推送 tag 触发 `.github/workflows/publish.yml`：生成 `kaa/metadata.py` 与资源代码 → 构建 wheel + sdist → 发布 PyPI（Trusted Publishing OIDC）→ 正式发布 Release（附 wheel/sdist 与 `tools/release_notes.py` 生成的说明）
   - tag 与项目版本不一致时工作流直接失败；PyPI 项目需预先配置本仓库的 trusted publisher
   - 手动触发 `workflow_dispatch` 可只构建、只发 PyPI 或只建 Release；勾选 `draft_release` 可改为草稿，仅用于测试
   - 本地完整构建仍可用 `just build`（= `just package` + `just build-bootstrap`）；前置为 `just` 已安装、Python 3.10 环境并 `uv sync`