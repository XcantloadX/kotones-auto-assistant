"""错误上报时的截图/视频上传模块。

将截图或崩溃录屏上传到 Cloudflare Worker（转发至 Google Drive），返回服务端
分配的 UUID。该 ID 作为 tag 附加到 Sentry 报告，便于在 Drive 中检索对应文件。
所有失败均静默降级（仅记 warning 日志并返回 None），绝不阻断错误上报链路。

截图来源优先复用内存中上次的截图数据（``vars.screenshot_data``），无数据时才
现场截图；上传成功后在 UUID 前追加 ``[last]``/``[now]`` 前缀，便于在 Drive 中
区分截图来源。

截图上传覆盖三条上报路径：
1. 异常上报：_capture_sentry 在 capture_exception 前同步上传。
2. 日志上报：screenshot_before_send 钩子为 error/critical/fatal 级别的纯日志事件
   上传（异常事件由 _capture_sentry 处理，这里不再重复）。已知良性的日志消息
   （见 _SKIP_UPLOAD_MESSAGE_FRAGMENTS）会跳过上传，避免刷屏 Drive。
3. 带 exc_info 的日志上报：LoggingIntegration 会把这类 error 日志转成含
   ``exception`` 的事件（mechanism.type 为 ``logging``），它们同样未经
   _capture_sentry 同步处理截图，钩子识别后补上传。

崩溃视频上传仅覆盖异常上报路径：_capture_sentry 在截图上传前先启动后台录屏
转码（与截图上传并行），随后有界等待编码完成并上传 MP4，ID 写入 Sentry 的
``video_id`` tag。视频与截图共用 ``upload_screenshot`` consent 开关与
每分钟上传节流（一次崩溃最多占 2 次额度）。
"""

import logging
import os
import threading
import time
from collections import deque
from typing import TYPE_CHECKING, Callable, cast

import requests

from kaa.constants import SCREENSHOT_UPLOAD_URL
from kotonebot.app.profile import ProfileStore

from kaa.config.schema import KaaConfig
from kaa.config.shared import KaaSharedSettings
from kaa.util.telemetry import is_dev, is_enabled

if TYPE_CHECKING:
    from sentry_sdk.types import Event, Hint

logger = logging.getLogger(__name__)

# Cloudflare Worker 侧单个文件大小上限（413 判定阈值；图片视频统一 3MiB）。
_MAX_BYTES = 3 * 1024 * 1024

# 单进程内每分钟最多尝试的上传次数。与 Worker 侧 IP 限流一致，避免触发 429。
_MAX_UPLOADS_PER_MINUTE = 5

# 已知良性日志错误：消息包含以下任一片段时跳过截图上传（不影响 Sentry 上报本身）。
# 如「未找到 +30 选项，改选第二个按钮」属于游戏 UI 识别的可恢复分支，无需浪费云盘配额。
_SKIP_UPLOAD_MESSAGE_FRAGMENTS = (
    'Failed to find +30 option',
)

# 上传尝试的时间戳滑动窗口（monotonic），跨线程用锁保护。
_upload_attempt_lock = threading.Lock()
_upload_attempt_times: deque[float] = deque()


def _allow_upload() -> bool:
    """按每分钟上限节流上传尝试；放行时记录本次尝试时间戳。"""
    now = time.monotonic()
    with _upload_attempt_lock:
        while _upload_attempt_times and now - _upload_attempt_times[0] >= 60:
            _upload_attempt_times.popleft()
        if len(_upload_attempt_times) >= _MAX_UPLOADS_PER_MINUTE:
            return False
        _upload_attempt_times.append(now)
        return True


def _is_skipped_log_message(message: str) -> bool:
    """判断日志消息是否命中免上传清单。"""
    return any(frag in message for frag in _SKIP_UPLOAD_MESSAGE_FRAGMENTS)


def _is_logging_mechanism_exception(data: dict) -> bool:
    """判断是否为 LoggingIntegration 经 exc_info 生成的异常事件。

    ``logger.error(..., exc_info=True)`` 产生的 Sentry 事件同样携带
    ``exception``，但其 mechanism.type 为 ``logging``，未经
    handle_exception/_capture_sentry 同步处理截图，需要由钩子补上传。
    而 capture_exception 上报的事件（mechanism 为 ``generic`` 等）已由
    上报方处理过截图，这里跳过以免重复上传。
    """
    try:
        values = data.get('exception') or {}
        values = values.get('values') or []
        return any(
            isinstance(v, dict)
            and isinstance(v.get('mechanism'), dict)
            and v['mechanism'].get('type') == 'logging'
            for v in values
        )
    except Exception:
        return False


def screenshot_before_send(
    event: 'Event',
    hint: 'Hint',
    *,
    store: ProfileStore[KaaConfig, KaaSharedSettings],
) -> 'Event | None':
    """Sentry before_send 钩子：为 error 级别的纯日志事件附加截图上传。

    异常事件（event 含 ``exception``）已由 _capture_sentry 同步上传，此处仅覆盖
    LoggingIntegration 上报的 error/critical/fatal 日志事件；其中经 exc_info 生成
    的异常事件（mechanism.type 为 ``logging``）未经同步上传，同样补传截图。
    命中免上传清单的已知良性消息直接放行（不上传）。任何失败都只降级日志，
    不改动事件本身。

    :param event: Sentry 事件字典（scope tag 已合并）。
    :param hint: Sentry 事件附带元数据（此处未使用）。
    :return: 原事件（可能已追加 ``tags.screenshot_id``）；本实现从不返回 None。
    """
    # 事件以 TypedDict 传入，统一转成普通 dict 进行读写，规避 TypedDict 的静态限制。
    data: dict = cast(dict, event)

    # 异常事件由 _capture_sentry 处理截图上传，避免重复；但
    # LoggingIntegration 经 exc_info 生成的异常事件（mechanism.type == 'logging'）
    # 未走该路径，需要在这里补上传。
    if data.get('exception') and not _is_logging_mechanism_exception(data):
        return event
    # 仅处理 error 级及以上的日志事件。
    if data.get('level') not in ('error', 'critical', 'fatal'):
        return event

    logentry = data.get('logentry')
    message = ''
    if isinstance(logentry, dict):
        message = str(logentry.get('message') or logentry.get('formatted') or '')
    if not message:
        message = str(data.get('message') or '')
    # 已知良性消息免上传。
    if _is_skipped_log_message(message):
        return event

    try:
        screenshot_id = upload_report_screenshot(store=store)
        if screenshot_id:
            data.setdefault('tags', {})['screenshot_id'] = screenshot_id
    except Exception:
        # 截图/上传失败一律降级，不影响 Sentry 上报主流程。
        logger.warning('Failed to attach screenshot for log error event.', exc_info=True)
    return event


def make_screenshot_hook(
    store: ProfileStore[KaaConfig, KaaSharedSettings],
) -> 'Callable[[Event, Hint], Event | None]':
    """构造 Sentry before_send 钩子，并把配置 store 绑定进去。

    :param store: 配置 store。
    :return: 可直接传给 ``sentry_sdk.init(before_send=...)`` 的钩子。
    """

    def _hook(event: 'Event', hint: 'Hint') -> 'Event | None':
        return screenshot_before_send(event, hint, store=store)

    return _hook


def _resolve_report_screenshot() -> tuple[object | None, str]:
    """解析错误上报用的截图：优先复用上次截图数据，无数据时才现场截图。

    :return: ``(image_bgr, prefix)``。image_bgr 为 OpenCV BGR 截图数组；
        prefix 为 ``'last'``（复用上次截图）或 ``'now'``（现场截图）。
        两者都取不到时返回 ``(None, '')``。
    """
    # 优先复用自动化上下文中最近一次截图（报错现场前的画面）。
    try:
        from kotonebot.backend.context import ContextStackVars  # noqa: PLC0415
        stack = ContextStackVars.current()
        if stack is not None and stack._screenshot is not None:
            return stack._screenshot, 'last'
    except Exception:
        # 读取上次截图失败时降级为现场截图。
        logger.debug('Failed to read last screenshot data.', exc_info=True)
    # 无上次截图数据时现场截一张。
    try:
        from kotonebot import device  # noqa: PLC0415
        return device.screenshot(), 'now'
    except Exception:
        logger.warning('Failed to take a fresh screenshot.', exc_info=True)
    return None, ''


def upload_report_screenshot(
    *,
    store: ProfileStore[KaaConfig, KaaSharedSettings],
) -> str | None:
    """错误上报时上传截图：优先复用上次截图数据，无数据时现场截图。

    上传成功后返回带来源前缀（``[last]``/``[now]``）的截图 ID，用于
    Sentry 的 ``screenshot_id`` tag 区分截图是复用还是新截。

    :return: 成功返回 ``[last]<uuid>`` 或 ``[now]<uuid>``；遥测未启用、
        上传失败或截图不可用时返回 None。
    """
    image_bgr, prefix = _resolve_report_screenshot()
    if image_bgr is None:
        return None
    upload_id = upload_screenshot(image_bgr, store=store)
    if upload_id:
        return f'[{prefix}]{upload_id}'
    return None


def _post_media(
    data: bytes,
    content_type: str,
    *,
    store: ProfileStore[KaaConfig, KaaSharedSettings],
) -> str | None:
    """向上传服务 POST 二进制并解析返回的 UUID。

    唯一的网络出口：遥测未启用/开发模式/触发节流时直接返回 None，
    调用方无需各自重复门限。

    :param data: 待上传的完整文件字节。
    :param content_type: 文件 MIME 类型（服务端按此校验类型与大小上限）。
    :return: 成功返回服务端分配的 UUID；门限拦截/超限/失败返回 None。
    """
    # 遥测未启用或开发模式下不产生任何网络请求。
    if is_dev() or not is_enabled(store):
        return None
    # 达到每分钟上传上限时静默跳过，避免触发 Worker 侧 429。
    if not _allow_upload():
        logger.debug('Media upload rate limit reached, skipping.')
        return None
    try:
        resp = requests.post(
            f'{SCREENSHOT_UPLOAD_URL}/upload',
            headers={'Content-Type': content_type},
            data=data,
            timeout=60,
            proxies={'http': '', 'https': ''},
        )
        if resp.status_code == 201:
            payload = resp.json()
            upload_id = payload.get('id') if isinstance(payload, dict) else None
            if upload_id:
                return str(upload_id)
            logger.warning('Media upload returned 201 but missing id: %r', payload)
        elif resp.status_code == 413:
            logger.warning('Media upload rejected (too large): HTTP 413')
        else:
            logger.warning('Media upload failed: HTTP %s', resp.status_code)
    except Exception:
        # 网络错误/解析失败等一律降级，不影响 Sentry 上报主流程。
        logger.warning('Failed to upload media.', exc_info=True)
    return None


def upload_screenshot(
    image_bgr,
    *,
    store: ProfileStore[KaaConfig, KaaSharedSettings],
) -> str | None:
    """上传截图到图片上传服务，成功后返回分配的 UUID。

    :param image_bgr: OpenCV BGR 格式截图数组（cv2.imencode 可直接编码）。
    :return: 上传成功返回服务端分配的 UUID；遥测未启用/服务不可达/超限时返回 None。
    """
    try:
        import cv2

        # 编码为 PNG；超过 3MiB 时按 0.7 倍循环缩放直至达标（Worker 会拒绝 413）。
        data = cv2.imencode('.png', image_bgr)[1].tobytes()
        scale = 1.0
        while len(data) >= _MAX_BYTES and scale > 0.1:
            scale *= 0.7
            resized = cv2.resize(
                image_bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA
            )
            data = cv2.imencode('.png', resized)[1].tobytes()

        return _post_media(data, 'image/png', store=store)
    except Exception:
        # 编码失败等一律降级，不影响 Sentry 上报主流程。
        logger.warning('Failed to encode screenshot.', exc_info=True)
    return None


def upload_video_file(
    path: str,
    *,
    store: ProfileStore[KaaConfig, KaaSharedSettings],
) -> str | None:
    """上传崩溃录屏 MP4 到上传服务，成功后返回分配的 UUID。

    与截图共用 consent 门控（``upload_screenshot`` 开关）与每分钟节流；
    超过 Worker 大小上限（3MiB）或文件缺失时直接跳过。

    :param path: ``ScreenRecorder.dump_for_crash`` 返回的本地 MP4 路径。
    :return: 上传成功返回服务端分配的 UUID（调用方写入 Sentry ``video_id``
        tag）；遥测未启用/文件不可用/超限/上传失败时返回 None。
    """
    try:
        size = os.path.getsize(path)
    except OSError:
        logger.warning('Crash video file not found: %s', path)
        return None
    if size > _MAX_BYTES:
        logger.warning('Crash video too large (%d bytes), skipping upload.', size)
        return None

    try:
        with open(path, 'rb') as f:
            data = f.read()
    except OSError:
        logger.warning('Failed to read crash video file: %s', path)
        return None
    return _post_media(data, 'video/mp4', store=store)
