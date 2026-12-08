"""kaa 配置 store 的构造。"""

from pathlib import Path

from kotonebot.app.profile import ProfileStore

from .migrations import migration_chain
from .paths import profile_paths
from .schema import KaaConfig
from .shared import KaaSharedSettings


def create_store(root: str | Path | None = None) -> ProfileStore[KaaConfig, KaaSharedSettings]:
    """创建指向 kaa 配置目录的 store。

    :param root: 配置根目录；为 None 时使用 :func:`kaa.config.paths.conf_root`。
    :returns: 配置 store。
    """
    return ProfileStore(
        paths=profile_paths(root),
        profile_model=KaaConfig,
        shared_model=KaaSharedSettings,
        migration_chain=migration_chain,
    )
