"""游戏相关 API 的响应模型与高层封装。"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kaa.dmm import auth as _dmm_auth
from kaa.dmm.errors import DmmApiError
from kaa.dmm.session import DgpSession

logger = logging.getLogger(__name__)


@dataclass
class LaunchInfo:
    """launch API 的响应数据。"""
    product_id: str
    title: str | None
    latest_version: str | None
    exec_file_name: str | None
    execute_args: list[str]
    sign: str | None
    file_list_url: str | None
    drm_auth_token: str | None
    raw: dict[str, Any] = field(repr=False, default_factory=dict)

    @classmethod
    def from_response(cls, product_id: str, data: dict[str, Any]) -> LaunchInfo:
        return cls(
            product_id=product_id,
            title=data.get('title'),
            latest_version=data.get('latest_version'),
            exec_file_name=data.get('exec_file_name'),
            execute_args=data.get('execute_args', '').split() if data.get('execute_args') else [],
            sign=data.get('sign'),
            file_list_url=data.get('file_list_url'),
            drm_auth_token=data.get('drm_auth_token'),
            raw=data,
        )


@dataclass
class MyGame:
    """mygames API 返回的一个游戏。"""
    product_id: str
    game_type: str | None
    version: str | None
    path: Path | None
    raw: dict[str, Any] = field(repr=False, default_factory=dict)

    @classmethod
    def from_response(cls, data: dict[str, Any]) -> MyGame:
        detail = data.get('detail') or {}
        path = detail.get('path')
        return cls(
            product_id=data.get('product_id', ''),
            game_type=data.get('gameType') or data.get('game_type'),
            version=detail.get('version'),
            path=Path(path) if path else None,
            raw=data,
        )


def read_dmmgame_cnf() -> list[dict[str, Any]]:
    """读取本机 DMM Game Player 的 dmmgame.cnf (已安装游戏列表)。"""
    auth = _dmm_auth

    data_dir = auth.local_dmm_data_dir()
    if data_dir is None:
        return []
    cnf = data_dir / 'dmmgame.cnf'
    if not cnf.exists():
        return []
    return json.loads(cnf.read_text(encoding='utf-8')).get('contents', [])


def local_game_info(product_id: str) -> dict[str, Any] | None:
    """从 dmmgame.cnf 查找本机已安装游戏的信息 (含 detail.path 与 detail.version)。"""
    for content in read_dmmgame_cnf():
        if content.get('productId') == product_id:
            return content
    return None


def local_game_dir(product_id: str) -> Path | None:
    """获取本机已安装游戏的目录 (来自 dmmgame.cnf)。未安装时返回 None。"""
    info = local_game_info(product_id)
    path = (info or {}).get('detail', {}).get('path')
    return Path(path) if path else None


def launch_game(session: DgpSession, product_id: str, game_type: str = 'GCL') -> LaunchInfo:
    """调用 launch API。返回的 LaunchInfo 含启动参数与更新检查所需信息。"""
    return LaunchInfo.from_response(product_id, session.launch(product_id, game_type))


def build_launch_command(launch_info: LaunchInfo, install_dir: Path, extra_args: list[str] | None = None) -> list[str]:
    """根据 launch 响应构造直接启动游戏的命令行。"""
    if not launch_info.exec_file_name:
        raise DmmApiError({'result_code': -1, 'error': 'launch response has no exec_file_name'})
    exe = Path(install_dir) / launch_info.exec_file_name
    return [str(exe), *launch_info.execute_args, *(extra_args or [])]


def start_game_direct(launch_info: LaunchInfo, install_dir: Path, extra_args: list[str] | None = None) -> int:
    """绕过 DMM 客户端直接启动游戏进程, 返回 PID。需要先调用 launch_game。

    注意: 直接启动依赖 launch API 返回的 execute_args (内含 viewer_id 等参数)。
    """
    import subprocess

    command = build_launch_command(launch_info, Path(install_dir), extra_args)
    logger.info('Starting game: %s', command[0])
    # CREATE_NO_WINDOW 避免弹出控制台
    return subprocess.Popen(command, cwd=str(install_dir), creationflags=0x08000000).pid


def check_update(session: DgpSession, product_id: str, game_type: str = 'GCL') -> tuple[LaunchInfo, str | None]:
    """检查更新。返回 (launch 信息, 本地版本号)。

    本地版本号来自 dmmgame.cnf; 本机未安装该游戏时为 None。
    """
    info = launch_game(session, product_id, game_type)
    local = local_game_info(product_id)
    local_version = (local or {}).get('detail', {}).get('version')
    return info, local_version


def set_local_version(product_id: str, version: str) -> bool:
    """更新完成后把新版本号写回 dmmgame.cnf (与官方客户端行为一致)。"""
    auth = _dmm_auth

    data_dir = auth.local_dmm_data_dir()
    if data_dir is None:
        return False
    cnf = data_dir / 'dmmgame.cnf'
    if not cnf.exists():
        return False
    config = json.loads(cnf.read_text(encoding='utf-8'))
    found = False
    for content in config.get('contents', []):
        if content.get('productId') == product_id:
            detail = content.setdefault('detail', {})
            detail['version'] = version
            found = True
    if not found:
        return False
    # 写入前备份
    backup = cnf.with_suffix('.cnf.bak')
    backup.write_bytes(cnf.read_bytes())
    cnf.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
    logger.info('Updated dmmgame.cnf version to %s (backup: %s)', version, os.path.basename(backup))
    return True
