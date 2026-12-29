"""DMM Game Player API 的错误类型。

API 响应为 JSON, 其中 result_code == 100 表示成功, 其余为错误。
result_code 的含义参考官方客户端的 API_ERROR_CODE 与 DMMGamePlayerFastLauncher。
"""
from __future__ import annotations

from typing import Any


class DmmApiError(Exception):
    """DMM API 返回了非成功 (result_code != 100) 的响应。"""
    # 官方客户端 API_ERROR_CODE 中对应的错误码, 子类各自指定。
    RESULT_CODE: int | None = None

    def __init__(self, response: dict[str, Any]):
        self.result_code: int = response['result_code']
        self.error: str | None = response.get('error')
        self.response = response
        super().__init__(f'{self.error} (result_code: {self.result_code})')

    @classmethod
    def from_response(cls, response: dict[str, Any]) -> DmmApiError:
        for error in cls.__subclasses__():
            if error.RESULT_CODE == response['result_code']:
                return error(response)
        return cls(response)


class DmmLoginRequiredError(DmmApiError):
    """accessToken 缺失或已过期, 需要重新登录 (203 LOGIN_REQUIRED)。"""
    RESULT_CODE = 203


class DmmDeviceCheckError(DmmApiError):
    """设备校验失败 (307 DEVICE_CHECK_FAILURE)。"""
    RESULT_CODE = 307


class DmmAgreementRequiredError(DmmApiError):
    """未同意游戏使用条款 (308 NOT_CONSENT_AGREEMENT)。"""
    RESULT_CODE = 308


class DmmVersionTooOldError(DmmApiError):
    """客户端版本过旧, 被 DMM 拒绝 (912)。需要更新 Client-Version。"""
    RESULT_CODE = 912


def check_response(response: dict[str, Any]) -> dict[str, Any]:
    """校验 API 响应, 非 100 时抛出对应类型的 DmmApiError。"""
    if response['result_code'] != 100:
        raise DmmApiError.from_response(response)
    return response
