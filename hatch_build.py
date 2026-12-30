"""Hatchling build hook.

默认跳过。设置 KAA_BUILD_DEVTOOLS=1 时，直接调用 kotonebot 自己的
PEP 517 build backend，由它负责 npm 构建并产出 devtools/web/dist，
而不是在这里重写一遍构建逻辑。

backend 名从 kotonebot 的 pyproject.toml 读取，不硬编码——这样
kotonebot 换构建后端时，这边不需要跟着改。
"""

import os
import tempfile
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    import tomli as tomllib

from hatchling.builders.hooks.plugin.interface import BuildHookInterface
from pyproject_hooks import BuildBackendHookCaller


class Hook(BuildHookInterface):
    def initialize(self, version: str, build_data: dict) -> None:
        # 仅非 editable wheel 才打包 kotonebot，避免开发环境下实体副本遮蔽 editable 的 vendor/kotonebot
        if version != 'editable':
            force_include = build_data.setdefault('force_include', {})
            force_include['vendor/kotonebot/kotonebot'] = 'kotonebot'

        if os.environ.get('KAA_BUILD_DEVTOOLS') != '1':
            self.app.display_info('skip devtools frontend build (KAA_BUILD_DEVTOOLS != 1)')
            return

        kb_root = Path(self.root) / 'vendor' / 'kotonebot'
        build_system = tomllib.loads(
            (kb_root / 'pyproject.toml').read_text(encoding='utf-8')
        )['build-system']

        caller = BuildBackendHookCaller(
            source_dir=str(kb_root),
            build_backend=build_system['build-backend'],
            backend_path=build_system.get('backend-path') or None,
        )
        with tempfile.TemporaryDirectory() as out:
            self.app.display_info(f"invoking {build_system['build-backend']}")
            caller.build_wheel(out)
