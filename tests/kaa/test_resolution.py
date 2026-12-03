"""分辨率错误文案测试。异常处理统一由 error_handler 承担。"""

from unittest import TestCase

from kaa.main.kaa import build_resolution_error_message


class TestBuildResolutionErrorMessage(TestCase):
    def test_message_contains_resolution(self):
        # 文案应包含实际分辨率，便于用户定位问题
        msg = build_resolution_error_message((1020, 1553))
        self.assertIn('1020x1553', msg)

    def test_message_contains_expected_resolution(self):
        # 文案应给出期望的逻辑分辨率与修复指引
        msg = build_resolution_error_message((1020, 1553))
        self.assertIn('720x1280', msg)
