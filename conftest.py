"""pytest 启动期配置。

``vendor/kotonebot/tests`` 与仓库根 ``tests`` 都使用顶层 ``tests`` 包名；
importlib 模式避免两套同名包在 prepend 导入模式下互相遮蔽。
"""

from __future__ import annotations

import pytest


def pytest_configure(config: pytest.Config) -> None:
    config.option.importmode = "importlib"
