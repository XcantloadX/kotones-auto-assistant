"""kaa 的配置目录位置。"""

from pathlib import Path

from kotonebot.app.profile import ProfilePaths

SCHEDULER_FILENAME = '_scheduler.json'
"""定时任务配置文件名。"""
PRODUCE_DIRNAME = 'produce'
"""培育方案目录名。"""


def conf_root() -> Path:
    """返回配置根目录。

    相对进程工作目录解析，与日志目录保持同一基准。

    :returns: 配置根目录路径。
    """
    return Path.cwd() / 'conf'


def profile_paths(root: str | Path | None = None) -> ProfilePaths:
    """构造 kaa 的配置目录布局。

    kaa 的档案放在 ``conf/profiles`` 子目录下。

    :param root: 配置根目录；为 None 时使用 :func:`conf_root`。
    :returns: 配置目录布局。
    """
    return ProfilePaths.of(root if root is not None else conf_root())
