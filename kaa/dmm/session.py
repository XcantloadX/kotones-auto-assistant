"""模拟 DMM Game Player 5 客户端的 HTTP 会话。

接口参考 DMMGamePlayerFastLauncher 的 dgp_session.py。登录态通过请求头
``actauth: <accessToken>`` 携带, 所有响应 ``result_code != 100`` 视为错误
(见 kaa.dmm.errors)。

Client-Version 会在运行时从 DMM 官方更新源 (electron-updater feed) 自动获取,
获取失败时回退到内置兜底常量。
"""
from __future__ import annotations

import hashlib
import logging
import random
import time
import typing
from collections.abc import Callable
from typing import Any

import requests
import requests.cookies
from requests.adapters import HTTPAdapter

from kaa.dmm.errors import check_response

logger = logging.getLogger(__name__)

# 官方客户端更新源 (electron-updater feed), 返回 latest.yml。
_UPDATE_FEED_URL = 'https://dlapp-dmmgameplayer.games.dmm.com/latest.yml'
# 运行时获取版本失败时的兜底值。DMM 会拒绝过旧的版本 (result_code 912),
# 因此此常量过期后需要手动更新。
_DGP5_VERSION_FALLBACK = '5.5.30'
_ELECTRON_VERSION = '45.3.3'
_VERSION_TTL_SECONDS = 24 * 60 * 60
# 网络请求重试次数与间隔（秒）。最多重试 5 次，每次间隔 2s。
MAX_RETRIES = 5
RETRY_INTERVAL = 2.0

_version_cache: tuple[float, str] | None = None
"""(获取时间, 版本号) 的进程内缓存。"""


def get_client_version() -> str:
    """获取 DMM Game Player 最新客户端版本号, 带 24h 进程内缓存。"""
    global _version_cache
    now = time.monotonic()
    if _version_cache is not None and now - _version_cache[0] < _VERSION_TTL_SECONDS:
        return _version_cache[1]
    last_exc: Exception | None = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            res = requests.get(_UPDATE_FEED_URL, timeout=10)
            res.raise_for_status()
            for line in res.text.splitlines():
                if line.startswith('version:'):
                    version = line.split(':', 1)[1].strip()
                    if version:
                        logger.info('Fetched DGP5 client version: %s', version)
                        _version_cache = (now, version)
                        return version
            logger.warning('latest.yml has no "version" field, using fallback.')
            return _DGP5_VERSION_FALLBACK
        except Exception as e:  # noqa: BLE001 网络失败时重试, 最终降级到内置常量
            last_exc = e
            if attempt == MAX_RETRIES:
                logger.warning('Failed to fetch DGP5 client version after %d attempts (%s), using fallback %s.',
                               MAX_RETRIES, e, _DGP5_VERSION_FALLBACK)
                break
            logger.warning('Failed to fetch DGP5 client version (attempt %d/%d): %s, retrying in %ss...',
                           attempt, MAX_RETRIES, e, RETRY_INTERVAL)
            time.sleep(RETRY_INTERVAL)
    assert last_exc is not None
    return _DGP5_VERSION_FALLBACK


def _retry(fn: Callable[[], requests.Response], desc: str) -> requests.Response:
    """执行请求并在 requests.RequestException 时重试。

    最多重试 :data:`MAX_RETRIES` 次, 每次间隔 :data:`RETRY_INTERVAL` 秒。
    注意: 流式下载 (stream=True) 的中途断开发生在响应体读取阶段,
    不经过本函数, 由调用方 (kaa.dmm.update) 自行重试并断点续传。
    """
    last_exc: Exception | None = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            return fn()
        except requests.RequestException as e:
            last_exc = e
            if attempt == MAX_RETRIES:
                logger.error('Request %s failed after %d attempts.', desc, MAX_RETRIES)
                raise
            logger.warning('Request %s failed (attempt %d/%d): %s, retrying in %ss...',
                           desc, attempt, MAX_RETRIES, e, RETRY_INTERVAL)
            time.sleep(RETRY_INTERVAL)
    raise cast(Exception, last_exc)


class DgpSessionUtils:
    @staticmethod
    def gen_rand_hex() -> str:
        return hashlib.sha256(str(random.random()).encode()).hexdigest()

    @staticmethod
    def gen_rand_address() -> str:
        """生成随机的假 MAC 地址, 避免向 DMM 发送真实硬件信息。"""
        hex_ = DgpSessionUtils.gen_rand_hex()
        return ':'.join(hex_[x:x + 2] for x in range(0, 12, 2))


class DgpSession:
    """DMM GAMES PLAYER API 的客户端。actauth 即请求头中的 accessToken。"""

    HEADERS: typing.ClassVar[dict[str, str]] = {
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8',
        'Upgrade-Insecure-Requests': '1',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36',
    }
    DGP5_HEADERS: typing.ClassVar[dict[str, str]] = {
        'Connection': 'keep-alive',
        'Client-App': 'DMMGamePlayer5',
        'Sec-Fetch-Site': 'none',
        'Sec-Fetch-Mode': 'no-cors',
        'Sec-Fetch-Dest': 'empty',
        'Accept-Language': 'ja',
        'Priority': 'u=1, i',
    }
    # 随机设备参数, 不发送真实硬件信息。
    DGP5_DEVICE_PARAMS: typing.ClassVar[dict[str, str]] = {
        'mac_address': DgpSessionUtils.gen_rand_address(),
        'hdd_serial': DgpSessionUtils.gen_rand_hex(),
        'motherboard': DgpSessionUtils.gen_rand_hex(),
        'user_os': 'win',
    }

    API_DGP = 'https://apidgp-gameplayer.games.dmm.com{0}'
    LAUNCH_CL = API_DGP.format('/v5/r2/launch/cl')
    LAUNCH_PKG = API_DGP.format('/v5/r2/launch/pkg')
    INSTALL_CL = API_DGP.format('/v5/r2/install/cl')
    INSTALL_PKG = API_DGP.format('/v5/r2/install/pkg')
    MY_GAMES = API_DGP.format('/v5/mygames')
    MY_GAME_ADD = API_DGP.format('/v5/detail/mygame/add')
    UNINSTALL = API_DGP.format('/v5/uninstall')
    GAME_TYPE = API_DGP.format('/v5/gametype')
    AGREEMENT = API_DGP.format('/v5/agreement')
    AGREEMENT_CONFIRM_CL = API_DGP.format('/v5/agreement/confirm/client')
    AGREEMENT_CONFIRM_PKG = API_DGP.format('/v5/agreement/confirm/pkg')
    USER_INFO = API_DGP.format('/v5/userinfo')
    CHECK_ACCESS_TOKEN = API_DGP.format('/v5/auth/accesstoken/check')
    ACCESS_TOKEN = API_DGP.format('/v5/auth/accesstoken/issue')
    LOGIN_URL = API_DGP.format('/v5/auth/login/url')

    MAX_CONNECTIONS = 32
    LAUNCH_GAME_OS = 'win'

    def __init__(self, access_token: str | None = None):
        self.actauth: dict[str, str] = {'accessToken': access_token} if access_token else {}
        self.session = requests.Session()
        self.session.mount('https://', HTTPAdapter(pool_maxsize=self.MAX_CONNECTIONS))
        self.session.cookies = requests.cookies.RequestsCookieJar()
        self.session.cookies.set('age_check_done', '0', domain='.dmm.com', path='/')

    def get_access_token(self) -> str | None:
        return self.actauth.get('accessToken')

    def get_headers(self) -> dict[str, str]:
        headers = self.DGP5_HEADERS | {
            'User-Agent': f'DMMGamePlayer5-Win/{get_client_version()} Electron/{_ELECTRON_VERSION}',
            'Client-Version': get_client_version(),
        }
        token = self.get_access_token()
        if token:
            headers['actauth'] = token
        return headers

    def get(self, url: str, params: Any = None, **kwargs: Any) -> requests.Response:
        headers = self.HEADERS | (kwargs.pop('headers', None) or {})
        return self._do(lambda: self.session.get(url, headers=headers, params=params, **kwargs))

    def post(self, url: str, json: Any = None, **kwargs: Any) -> requests.Response:
        headers = self.HEADERS | (kwargs.pop('headers', None) or {})
        return self._do(lambda: self.session.post(url, headers=headers, json=json, **kwargs))

    def get_dgp(self, url: str, params: Any = None, **kwargs: Any) -> requests.Response:
        headers = self.get_headers() | (kwargs.pop('headers', None) or {})
        return self._do(lambda: self.session.get(url, headers=headers, params=params, **kwargs))

    def post_dgp(self, url: str, json: Any = None, **kwargs: Any) -> requests.Response:
        headers = self.get_headers() | (kwargs.pop('headers', None) or {})
        return self._do(lambda: self.session.post(url, headers=headers, json=json, **kwargs))

    def _do(self, fn: Callable[[], requests.Response]) -> requests.Response:
        """执行请求, 建立连接阶段失败时自动重试。

        流式下载响应体读取阶段的断开不在此处重试,
        由下载方 (kaa.dmm.update) 负责重试与断点续传。
        """
        return _retry(fn, 'DMM API request')

    def post_device_dgp(self, url: str, json: Any = None, **kwargs: Any) -> requests.Response:
        return self.post_dgp(url, json=(json or {}) | self.DGP5_DEVICE_PARAMS, **kwargs)

    # ---- 认证 ----

    def get_login_url(self) -> str:
        """获取网页登录地址。浏览器登录后回调到 login/success?code=... 页面。"""
        res = check_response(self.post_dgp(self.LOGIN_URL, json={'prompt': ''}).json())
        return res['data']['url']

    def login(self, code: str) -> None:
        """用登录回调页的 code 换取 accessToken。"""
        res = check_response(self.post_dgp(self.ACCESS_TOKEN, json={'code': code}).json())
        self.actauth = {'accessToken': res['data']['access_token']}

    def user_info(self) -> dict[str, Any]:
        """获取登录用户信息, 常用于校验 token 是否有效。"""
        return check_response(self.post_dgp(self.USER_INFO).json())

    def check_access_token(self) -> dict[str, Any]:
        return check_response(self.post_dgp(self.CHECK_ACCESS_TOKEN).json())

    # ---- 游戏 ----

    def _cl_or_pkg_url(self, base_cl: str, base_pkg: str, game_type: str) -> str:
        if game_type in ('GCL', 'ACL'):
            return base_cl
        if game_type in ('AMAIN', 'GMAIN'):
            return base_pkg
        raise ValueError(f'Unknown game_type: {game_type}')

    def launch(self, product_id: str, game_type: str) -> dict[str, Any]:
        """启动游戏 API。返回数据中含 latest_version / sign / file_list_url / exec_file_name 等。"""
        payload = {'product_id': product_id, 'game_type': game_type, 'game_os': self.LAUNCH_GAME_OS, 'launch_type': 'LIB'}
        url = self._cl_or_pkg_url(self.LAUNCH_CL, self.LAUNCH_PKG, game_type)
        return check_response(self.post_device_dgp(url, json=payload).json())['data']

    def install(self, product_id: str, game_type: str) -> dict[str, Any]:
        """安装游戏 API, 返回文件清单下载信息。"""
        payload = {'product_id': product_id, 'game_type': game_type, 'game_os': self.LAUNCH_GAME_OS}
        url = self._cl_or_pkg_url(self.INSTALL_CL, self.INSTALL_PKG, game_type)
        return check_response(self.post_device_dgp(url, json=payload).json())['data']

    def my_games(self) -> list[dict[str, Any]]:
        """获取账户的 My Games 列表。"""
        res = check_response(self.post_dgp(self.MY_GAMES, json={'user_os': self.LAUNCH_GAME_OS}).json())
        return res['data']

    def add_my_game(self, product_id: str, game_type: str) -> None:
        payload = {'product_id': product_id, 'game_type': game_type, 'game_os': self.LAUNCH_GAME_OS}
        check_response(self.post_dgp(self.MY_GAME_ADD, json=payload).json())

    def uninstall(self, product_id: str, game_type: str) -> None:
        payload = {'product_id': product_id, 'game_type': game_type, 'game_os': self.LAUNCH_GAME_OS}
        check_response(self.post_device_dgp(self.UNINSTALL, json=payload).json())

    def game_type(self, product_id: str, floor: str, domain: str) -> dict[str, Any]:
        """查询商店页游戏对应的 game_type。"""
        payload = {'product_id': product_id, 'floor_type': floor, 'domain': domain}
        return check_response(self.post_device_dgp(self.GAME_TYPE, json=payload).json())

    def agreement(self, product_id: str) -> dict[str, Any]:
        return check_response(self.post_dgp(self.AGREEMENT, json={'product_id': product_id}).json())

    def confirm_agreement(self, product_id: str, game_type: str) -> None:
        url = self.AGREEMENT_CONFIRM_CL if game_type in ('GCL', 'ACL') else self.AGREEMENT_CONFIRM_PKG
        check_response(self.post_dgp(url, json={'product_id': product_id, 'is_notification': False}).json())
