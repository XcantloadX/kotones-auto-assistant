"""Hatchling metadata hook.

把 vendored kotonebot 的运行时依赖合并进 kaa 的 Requires-Dist，
这样 kotonebot 改动依赖时 kaa 不需要手工同步。
"""

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    import tomli as tomllib
from pathlib import Path

from hatchling.metadata.plugin.interface import MetadataHookInterface


class Hook(MetadataHookInterface):
    def update(self, metadata: dict) -> None:
        root = Path(self.root)

        kb = tomllib.loads(
            (root / 'vendor' / 'kotonebot' / 'pyproject.toml').read_text(encoding='utf-8')
        )
        kb_opt = kb['project'].get('optional-dependencies', {})

        deps = list(kb['project']['dependencies'])
        deps += kb_opt.get('android', [])
        deps += [d for d in kb_opt.get('windows', []) if 'win32' in d]

        own = root / 'requirements-own.txt'
        if own.exists():
            for line in own.read_text(encoding='utf-8').splitlines():
                line = line.strip()
                if line and not line.startswith('#'):
                    deps.append(line)

        metadata['dependencies'] = deps
