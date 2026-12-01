# 开发
## 共通
1. 安装 [just](https://github.com/casey/just#packages) 构建工具。
2. 对于非 Windows 系统，你还需要手动安装 [PowerShell](https://learn.microsoft.com/zh-cn/powershell/scripting/install/installing-powershell-on-linux?view=powershell-7.5)。
3. 执行：
   ```bash
   git clone https://github.com/XcantloadX/kotones-auto-assistant.git
   cd kotones-auto-assistant
   # 创建 Python 3.10 环境
   # 这里以 uv 为例，你也可以使用 conda、pyenv 等
   uv sync --extra dev
   # 或者 pip install -e .[dev]
   just init # 必须先激活环境，再执行
   ```
4. 至少运行一次主程序：
   ```shell
   python -m kaa.main.cli
   # 或
   kaa
   ```
   如果你用 VSCode，可以直接启动配置“Gradio UI”。
5. 在启动后的 GUI 里改好各种配置，如模拟器设置、培育设置等

## VSCode
1. 进入“扩展 Extension”，搜索 `@recommended` ，然后安装里面的所有插件。
2. 打开 VSCode 设置，搜索 `python.analysis.supportRestructuredText` 并勾选。
3. 打开 VSCode 设置，搜索 `imageComments.pathMode` 并设置为 `relativeToWorkspace`。
4. 在 VSCode 中选择“Terminal” -> “Run Task” -> “Make Resource”并执行。

## 运行单个任务
VSCode：运行配置里选择 `Python: Current Module`。

PyCharm：使用刚刚创建的 Run Configuration。

## 打包 & 安装
本体：
```bash
just package
pip install --find-links=dist ksaa
```

启动器：
```bash
# 需要提前安装 Visual Studio 2022+ 和 C++ 构建工具。
just build-bootstrap
```
然后将 `dist/bootstrap.pyz` 与 `dist/kaa.exe` 复制到 kaa 根目录下。

## 备注
1. 所有 Python 脚本（包括 kaa 主体、tools 下脚本等）均需要以项目根目录为工作目录执行