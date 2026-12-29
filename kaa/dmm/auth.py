"""DMM accessToken 的缓存与获取。

token 来源优先级:
1. 缓存文件 (DPAPI 加密, 仅当前用户可解密);
2. 本机已安装的 DMM Game Player 客户端 (authAccessTokenData.enc, Electron safeStorage 格式);
3. 引导用户网页登录换取新 token (DgpSession.login)。
"""
from __future__ import annotations

import base64
import ctypes
import json
import logging
import os
from pathlib import Path

from kaa.dmm.errors import DmmLoginRequiredError
from kaa.dmm.session import DgpSession

logger = logging.getLogger(__name__)

_KERNEL32 = ctypes.WinDLL('kernel32') if os.name == 'nt' else None
_CRYPTPROTECT_UI_FORBIDDEN = 0x01

# 需要 pycryptodome 解密 safeStorage。延迟导入以便无该依赖的平台使用其余功能。


def _dpapi_protect(data: bytes) -> bytes:
    """用 Windows DPAPI 加密数据 (仅当前用户可解密)。"""
    import ctypes.wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [('cbData', ctypes.wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    if not ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(blob_in), None, None, None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out)):
        raise OSError('CryptProtectData failed')
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        _KERNEL32.LocalFree(blob_out.pbData)


def _dpapi_unprotect(data: bytes) -> bytes:
    """用 Windows DPAPI 解密数据。"""
    import ctypes.wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [('cbData', ctypes.wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out)):
        raise OSError('CryptUnprotectData failed')
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        _KERNEL32.LocalFree(blob_out.pbData)


def local_dmm_data_dir() -> Path | None:
    """本机 DMM Game Player 5 的数据目录。"""
    appdata = os.getenv('APPDATA')
    if not appdata:
        return None
    return Path(appdata) / 'dmmgameplayer5'


def local_dmm_token() -> dict[str, str] | None:
    """从本机 DMM Game Player 提取 accessToken。

    authAccessTokenData.enc 是 Electron safeStorage 格式:
    b"v10" + nonce(12B) + AES-GCM 密文 + mac(16B)。
    密钥位于 Local State 的 os_crypt.encrypted_key, 去掉 "DPAPI" 前缀后
    用 DPAPI 解密。DMM 客户端未登录时返回 None。
    """
    from Crypto.Cipher import AES

    data_dir = local_dmm_data_dir()
    if data_dir is None:
        return None
    token_path = data_dir / 'authAccessTokenData.enc'
    local_state_path = data_dir / 'Local State'
    if not token_path.exists() or not local_state_path.exists():
        return None
    try:
        encrypted_key = base64.b64decode(json.loads(local_state_path.read_text(encoding='utf-8'))['os_crypt']['encrypted_key'])[5:]
        key = _dpapi_unprotect(encrypted_key)
        encrypted = token_path.read_bytes()
        nonce, data, mac = encrypted[3:15], encrypted[15:-16], encrypted[-16:]
        cipher = AES.new(key, AES.MODE_GCM, nonce)
        return json.loads(cipher.decrypt_and_verify(data, mac).decode())
    except Exception as e:  # noqa: BLE001 解密失败时统一降级为 None
        logger.warning('Failed to extract token from local DMM Game Player: %s', e)
        return None


class TokenStore:
    """accessToken 的本地缓存, 文件用 DPAPI 加密。"""

    def __init__(self, path: Path):
        self.path = Path(path)

    def get(self) -> str | None:
        """读取缓存的 token。文件不存在或解密失败时返回 None。"""
        if not self.path.exists():
            return None
        try:
            token: dict[str, str] = json.loads(_dpapi_unprotect(self.path.read_bytes()).decode())
            return token.get('accessToken')
        except Exception as e:  # noqa: BLE001 缓存损坏时统一降级为 None
            logger.warning('Failed to read cached DMM token: %s', e)
            return None

    def set(self, token: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_bytes(_dpapi_protect(json.dumps({'accessToken': token}).encode()))

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


def default_token_store() -> TokenStore:
    """kaa 默认的 token 缓存路径: %LOCALAPPDATA%/kaa/dmm/token.bin (DPAPI 加密)。"""
    local_appdata = os.getenv('LOCALAPPDATA') or os.path.expanduser('~')
    return TokenStore(Path(local_appdata) / 'kaa' / 'dmm' / 'token.bin')


def create_session(token_store: TokenStore, *, prefer_local_dmm: bool = True) -> DgpSession:
    """创建带登录态的会话。

    依次尝试: 缓存 token -> 本机 DMM 客户端 token。两者都不可用时返回
    未登录的会话, 由调用方引导用户走 :meth:`ensure_login`。
    """
    token = token_store.get()
    if token is None and prefer_local_dmm:
        token_dict = local_dmm_token()
        if token_dict and token_dict.get('accessToken'):
            token = token_dict['accessToken']
            token_store.set(token)
            logger.info('Imported access token from local DMM Game Player.')
    return DgpSession(token)


def ensure_login(session: DgpSession, token_store: TokenStore) -> DgpSession:
    """确保会话可用: 校验当前 token, 失效则尝试重新提取。

    所有途径都失败时抛出 :class:`DmmLoginRequiredError`, 调用方应引导用户登录:
    ``url = session.get_login_url()`` -> 浏览器登录 -> ``login(code)``。
    """
    try:
        session.user_info()
        return session
    except DmmLoginRequiredError:
        pass

    # 缓存失效, 尝试从本机 DMM 重新提取
    token_dict = local_dmm_token()
    if token_dict and token_dict.get('accessToken'):
        session.actauth = token_dict
        token_store.set(token_dict['accessToken'])
        try:
            session.user_info()
            logger.info('Refreshed DMM access token from local DMM Game Player.')
            return session
        except DmmLoginRequiredError:
            pass

    raise DmmLoginRequiredError({'result_code': 203, 'error': 'No valid DMM access token available. Login required.'})


def login_interactive(token_store: TokenStore, *, open_browser: bool = True) -> DgpSession:
    """完整交互式登录: 打开浏览器登录页并等待用户粘贴回调 code。

    仅供 API 层验证使用, 后续接入 UI 后应由 UI 驱动 get_login_url/login 两步。
    """
    import webbrowser

    session = DgpSession()
    url = session.get_login_url()
    print(f'请在浏览器中登录 DMM: {url}')
    if open_browser:
        webbrowser.open(url)
    print('登录成功后, 浏览器会跳转到 login/success?code=... 页面 (可能显示错误页, 属正常现象)。')
    code = input('请输入 URL 中的 code 参数: ').strip()
    session.login(code)
    token_store.set(session.get_access_token() or '')
    return session
