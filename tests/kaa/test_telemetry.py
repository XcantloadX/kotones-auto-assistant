"""telemetry 同意机制的单元测试。

覆盖 kaa.util.telemetry 的非阻塞 setup() 与状态助手。
"""

from unittest import TestCase
from unittest.mock import MagicMock, patch

from kaa.config.shared import KaaSharedSettings
from kaa.util import telemetry


def _shared(sentry=None, screenshot=None, statics=None):
    """构造一个 telemetry.sentry / upload_screenshot / statics 可控的共享偏好。"""
    shared = KaaSharedSettings()
    shared.telemetry.sentry = sentry
    shared.telemetry.upload_screenshot = screenshot
    shared.telemetry.statics = statics
    return shared


def _store(shared):
    """构造只返回指定共享偏好的 store 替身。"""
    store = MagicMock()
    store.read_shared.return_value = shared
    return store


class TestTelemetryStateHelpers(TestCase):
    """验证 is_enabled / set_enabled 的判定与落盘。"""

    def test_is_enabled_true(self):
        self.assertTrue(telemetry.is_enabled(_store(_shared(True))))

    def test_is_enabled_false(self):
        self.assertFalse(telemetry.is_enabled(_store(_shared(False))))

    def test_set_enabled_persists_sentry(self):
        shared = _shared(None)
        store = _store(shared)
        telemetry.set_enabled(store, True)
        self.assertTrue(shared.telemetry.sentry)
        store.write_shared.assert_called_once_with(shared)


class TestTelemetrySetup(TestCase):
    """验证 setup() 非阻塞：开发环境 / 未启用时均不初始化 sentry。"""

    def test_dev_env_skips_init(self):
        fake_sentry = MagicMock()
        with patch.dict('sys.modules', {'sentry_sdk': fake_sentry}):
            with patch('kaa.util.telemetry.is_dev', return_value=True):
                telemetry.setup(_store(_shared(True, True, True)))
        fake_sentry.init.assert_not_called()

    def test_pending_consent_skips_init(self):
        # 任一配置为 None（待同意）时不初始化，也不弹控制台询问
        fake_sentry = MagicMock()
        with patch.dict('sys.modules', {'sentry_sdk': fake_sentry}):
            with patch('kaa.util.telemetry.is_dev', return_value=False):
                telemetry.setup(_store(_shared(None, None, None)))
        fake_sentry.init.assert_not_called()

    def test_disabled_skips_init(self):
        fake_sentry = MagicMock()
        with patch.dict('sys.modules', {'sentry_sdk': fake_sentry}):
            with patch('kaa.util.telemetry.is_dev', return_value=False):
                with patch('kaa.util.telemetry._attach_global_tags') as mock_tags:
                    telemetry.setup(_store(_shared(False, False, False)))
        fake_sentry.init.assert_not_called()
        mock_tags.assert_not_called()

    def test_enabled_initializes_sentry(self):
        fake_sentry = MagicMock()
        with patch.dict('sys.modules', {'sentry_sdk': fake_sentry}):
            with patch('kaa.util.telemetry.is_dev', return_value=False):
                with patch('kaa.util.telemetry._attach_global_tags') as mock_tags:
                    with patch('importlib.metadata.version', return_value='1.0.0'):
                        telemetry.setup(_store(_shared(True, False, False)))
        fake_sentry.init.assert_called_once()
        mock_tags.assert_called_once()

