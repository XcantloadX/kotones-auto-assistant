"""游戏文件清单对比与多线程下载 (检查更新 / 下载更新)。

移植自 DMMGamePlayerFastLauncher 的 game_files.py。更新流程:
1. launch/install API 返回 sign (CloudFront 签名 cookie) 与 file_list_url;
2. 拉取完整文件清单 (local_path / url / size / md5 / timestamp);
3. 对比本地文件 (size + mtime 标记缓存, 避免全量读盘) 找出过期文件;
4. 多线程下载过期文件, 下载顺序按大小均衡排布。

UpdateProgress 支持 on_update 回调, 按 0.15s 节流上报聚合进度
(百分比 / 已完成字节 / 速度 EMA), 供 task reporter / UI 展示。
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import logging
import os
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import cast
from urllib.parse import parse_qsl

from kaa.dmm.session import DgpSession, MAX_RETRIES, RETRY_INTERVAL

logger = logging.getLogger(__name__)

_MB = 1024 * 1024
_KB = 1024
# 速度计算的 EMA 平滑系数与最小时间差
_EMA_ALPHA = 0.25
_SPEED_MIN_DT = 0.05
# 回调节流间隔（秒）
_CALLBACK_INTERVAL = 0.15


def _fmt_size(n: int) -> str:
    if n >= _MB:
        return f'{n / _MB:.1f} MB'
    if n >= _KB:
        return f'{n / _KB:.1f} KB'
    return f'{n} B'


def _fmt_size_pair(downloaded: int, total: int) -> str:
    if total <= 0:
        return f'{_fmt_size(downloaded)} / —'
    if total >= _MB:
        return f'{downloaded / _MB:.1f} / {total / _MB:.1f} MB'
    if total >= _KB:
        return f'{downloaded / _KB:.1f} / {total / _KB:.1f} KB'
    return f'{downloaded} / {total} B'


def _fmt_speed(bps: float) -> str:
    if bps <= 0:
        return '—'
    if bps >= _MB:
        return f'{bps / _MB:.1f} MB/s'
    return f'{bps / _KB:.0f} KB/s'


class UpdatePhase(Enum):
    CHECK = 'check'
    DOWNLOAD = 'download'


class UpdateProgress:
    """update() 的进度 (字节)。下载线程写, 展示方读。

    :param on_update: 进度回调, 按 :data:`_CALLBACK_INTERVAL` 节流调用,
        参数为 dict: ``phase`` / ``percent`` / ``done`` / ``total`` /
        ``speed`` / ``speedText`` / ``sizeText``。速度为聚合 EMA。
    """

    def __init__(self, on_update: Callable[[dict], None] | None = None,
                 callback_interval: float = _CALLBACK_INTERVAL):
        self.lock = threading.Lock()
        self.phase = UpdatePhase.CHECK
        self.done = 0
        self.total = 0
        self._on_update = on_update
        self._callback_interval = callback_interval
        self._speed_ema = 0.0
        self._last_t = 0.0
        self._last_bytes = 0
        self._last_callback_t = 0.0

    def start(self, phase: UpdatePhase, total: int) -> None:
        with self.lock:
            self.phase, self.done, self.total = phase, 0, total
            self._speed_ema = 0.0
            self._last_t = time.monotonic()
            self._last_bytes = 0
        self._emit(force=True)

    def add(self, size: int, count_speed: bool = True) -> None:
        """累计完成字节。

        :param count_speed: False 时只推进进度而不计入速度计算
            （用于断点续传补记的已有字节，避免瞬时速度虚高）。
        """
        with self.lock:
            self.done += size
            if count_speed:
                self._tick(self.done)
            else:
                # 仅同步速度基线, 不产生瞬时速度
                self._last_bytes = self.done
                self._last_t = time.monotonic()
        self._emit()

    def read(self) -> tuple[UpdatePhase, int, int]:
        """返回 (阶段, 已完成字节, 本阶段总字节)。"""
        with self.lock:
            return self.phase, self.done, self.total

    def snapshot(self) -> dict:
        """返回当前进度的完整快照 dict（不经节流）。"""
        with self.lock:
            return self._payload()

    def _tick(self, done: int) -> None:
        """更新 EMA 速度（需持锁调用）。"""
        now = time.monotonic()
        dt = now - self._last_t
        if dt > _SPEED_MIN_DT:
            instant = max(0.0, (done - self._last_bytes) / dt)
            self._speed_ema = (
                instant if self._speed_ema == 0
                else _EMA_ALPHA * instant + (1 - _EMA_ALPHA) * self._speed_ema
            )
            self._last_t = now
            self._last_bytes = done

    def _payload(self) -> dict:
        """构造进度 dict（需持锁调用）。"""
        percent = round(min(100.0, self.done / self.total * 100), 1) if self.total else 0.0
        return {
            'phase': self.phase.value,
            'percent': percent,
            'done': self.done,
            'total': self.total,
            'speed': self._speed_ema,
            'speedText': _fmt_speed(self._speed_ema),
            'sizeText': _fmt_size_pair(self.done, self.total),
        }

    def _emit(self, force: bool = False) -> None:
        if self._on_update is None:
            return
        now = time.monotonic()
        if not force and now - self._last_callback_t < self._callback_interval:
            return
        with self.lock:
            payload = self._payload()
        self._last_callback_t = now
        try:
            self._on_update(payload)
        except Exception:
            logger.exception('Update progress callback failed')


@dataclass(frozen=True)
class GameFile:
    """文件清单中的一个文件。"""
    local_path: str
    url_path: str
    size: int
    hash: str
    timestamp: int
    check_hash: bool
    force_delete: bool

    CHUNK_SIZE = 1 << 20

    @classmethod
    def from_response(cls, file: dict) -> GameFile:
        return cls(
            local_path=file['local_path'],
            url_path=file['path'],
            size=file['size'],
            hash=file['hash'],
            timestamp=file['timestamp'],
            check_hash=file['check_hash_flg'],
            force_delete=file['force_delete_flg'],
        )

    def path(self, directory: Path) -> Path:
        return directory.joinpath(self.local_path[1:])

    def is_marked(self, directory: Path) -> bool:
        """文件是否仍是 mark() 留下的状态: 大小与修改时间一致。"""
        try:
            stat = self.path(directory).stat()
        except OSError:
            return False
        return stat.st_size == self.size and stat.st_mtime_ns // 1_000_000 == self.timestamp

    def is_intact(self, directory: Path) -> bool:
        """文件内容是否与清单一致 (读整个文件并计算 MD5)。"""
        path = self.path(directory)
        try:
            if path.stat().st_size != self.size:
                return False
            digest = hashlib.md5()
            with open(path, 'rb') as f:
                while chunk := f.read(self.CHUNK_SIZE):
                    digest.update(chunk)
        except OSError:
            return False
        return digest.hexdigest() == self.hash

    def mark(self, directory: Path) -> None:
        """把修改时间设为清单中的 timestamp, 下次 is_marked() 就无需读文件。"""
        path = self.path(directory)
        os.utime(path, ns=(path.stat().st_atime_ns, self.timestamp * 1_000_000))


@dataclass(frozen=True)
class GameFiles:
    """某游戏最新版本的全部文件及下载所需签名。"""
    session: DgpSession
    domain: str
    signature: dict[str, str]
    files: list[GameFile]

    CHECK_WORKERS = 10

    @classmethod
    def fetch(cls, session: DgpSession, sign: str, file_list_url: str) -> GameFiles:
        """sign 与 file_list_url 来自 launch/install 响应。"""
        data = session.get_dgp(session.API_DGP.format(file_list_url)).json()['data']
        return cls(session, data['domain'], cls.signature_of(sign), [GameFile.from_response(x) for x in data['file_list']])

    @staticmethod
    def signature_of(sign: str) -> dict[str, str]:
        """从签名 cookie 中提取 CloudFront 下载参数。"""
        cookie = dict(parse_qsl(sign.replace('; ', ';').replace(';', '&')))
        return {
            'Policy': cookie['CloudFront-Policy'],
            'Signature': cookie['CloudFront-Signature'],
            'Key-Pair-Id': cookie['CloudFront-Key-Pair-Id'],
        }

    def update(self, directory: Path, verify: bool = False, progress: UpdateProgress | None = None) -> list[GameFile]:
        """下载与清单不一致的文件, 返回这些文件。verify 会读全部文件 (能发现损坏文件)。"""
        progress = progress or UpdateProgress()
        outdated = self.outdated(directory, verify, progress)
        self.download(outdated, directory, progress)
        return outdated

    def outdated(self, directory: Path, verify: bool, progress: UpdateProgress) -> list[GameFile]:
        def is_outdated(file: GameFile) -> bool:
            if file.force_delete:
                file.path(directory).unlink(missing_ok=True)
                return False
            if not file.check_hash:
                # 游戏自己会改写的文件 (如设置文件): 只要存在即可
                return not file.path(directory).exists()
            if not verify and file.is_marked(directory):
                return False
            if not file.is_intact(directory):
                return True
            file.mark(directory)
            return False

        def check(file: GameFile) -> bool:
            outdated = is_outdated(file)
            progress.add(file.size)
            return outdated

        progress.start(UpdatePhase.CHECK, sum(x.size for x in self.files))
        return [file for file, outdated in self.each(check, self.files, self.CHECK_WORKERS) if outdated]

    def download(self, files: list[GameFile], directory: Path, progress: UpdateProgress) -> None:
        def save(file: GameFile) -> None:
            path = file.path(directory)
            path.parent.mkdir(parents=True, exist_ok=True)
            # counted: 本文件已向 progress 上报过的字节数, 用于跨重试去重
            counted = 0
            for attempt in range(1, MAX_RETRIES + 1):
                try:
                    # 断点续传: 从本地已有部分文件的大小处继续下载
                    downloaded = path.stat().st_size if path.exists() else 0
                    headers = {'Range': f'bytes={downloaded}-'} if downloaded > 0 else {}
                    with self.session.get(f'{self.domain}/{file.url_path}',
                                          params=self.signature, stream=True, headers=headers) as res:
                        if downloaded > 0 and res.status_code == 206:
                            # 续传: 服务端从断点开始返回剩余内容
                            res.raise_for_status()
                            append = True
                        else:
                            # 服务端不支持 Range (返回 200 全量) 或全新下载
                            res.raise_for_status()
                            append = False
                            counted = 0
                        if downloaded > counted:
                            progress.add(downloaded - counted, count_speed=False)
                            counted = downloaded
                        elif downloaded < counted:
                            counted = downloaded
                        mode = 'ab' if append and downloaded > 0 else 'wb'
                        with open(path, mode) as f:
                            for chunk in res.iter_content(GameFile.CHUNK_SIZE):
                                data = cast(bytes, chunk)
                                f.write(data)
                                progress.add(len(data))
                                counted += len(data)
                    # 下载完成后重新完整校验一次 MD5, 防止传输损坏。
                    # 校验失败时删除文件, 重试将从头完整下载。
                    if file.check_hash and not file.is_intact(directory):
                        logger.warning('Downloaded file failed MD5 check: %s, discarding.', file.local_path)
                        path.unlink(missing_ok=True)
                        counted = 0
                        raise IOError(f'Downloaded file failed MD5 check: {file.local_path}')
                    file.mark(directory)
                    return
                except Exception as e:
                    if attempt == MAX_RETRIES:
                        logger.error('Download %s failed after %d attempts.', file.url_path, MAX_RETRIES)
                        raise
                    logger.warning('Download %s failed (attempt %d/%d): %s, retrying in %ss...',
                                   file.url_path, attempt, MAX_RETRIES, e, RETRY_INTERVAL)
                    time.sleep(RETRY_INTERVAL)

        progress.start(UpdatePhase.DOWNLOAD, sum(x.size for x in files))
        for _ in self.each(save, self.download_order(files), self.session.MAX_CONNECTIONS):
            pass

    @staticmethod
    def download_order(files: list[GameFile]) -> list[GameFile]:
        """大文件优先, 小文件穿插其间, 使下载速度保持平稳。"""
        largest_first = deque(sorted(files, key=lambda x: x.size, reverse=True))
        total = sum(x.size for x in files)
        order: list[GameFile] = []
        size = 0
        while largest_first:
            behind = size * len(files) <= len(order) * total
            file = largest_first.popleft() if behind else largest_first.pop()
            order.append(file)
            size += file.size
        return order

    @staticmethod
    def each(task: Callable, files: list[GameFile], workers: int) -> Iterator[tuple[GameFile, bool]]:
        """并行执行 task, 按 (文件, 结果) 产出。"""
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            tasks = {pool.submit(task, x): x for x in files}
            for future in concurrent.futures.as_completed(tasks):
                yield tasks[future], future.result()


def download_update(session: DgpSession, launch_sign: str, file_list_url: str, install_dir: Path,
                    verify: bool = False, progress: UpdateProgress | None = None) -> list[GameFile]:
    """检查并下载更新的便捷入口。返回被更新 (重新下载) 的文件列表。"""
    game_files = GameFiles.fetch(session, launch_sign, file_list_url)
    return game_files.update(install_dir, verify=verify, progress=progress)
