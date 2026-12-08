"""配置业务规则校验的统一基础设施。

``ConfigIssue`` 由 kotonebot 提供，本模块只承载 KaaConfig（Profile 设置页）的
业务规则校验函数 ``validate_profile_config``。

与 Pydantic 的字段类型校验互补：这里只表达跨字段、跨选项的业务规则。
校验结果以结构化列表返回，由服务层（UI / 运行时）决定如何展示与拦截。
"""

from kotonebot.app.profile import ConfigIssue

from .base_config import TcpConnection
from .schema import KaaConfig


def validate_profile_config(config: KaaConfig) -> list[ConfigIssue]:
    """校验 KaaConfig（Profile 设置页）的业务规则。

    :param config: 待校验的配置对象。
    :return: 校验问题列表，为空表示无问题。
    """
    issues: list[ConfigIssue] = []

    backend = config.backend
    lc_type = backend.lifecycle.type
    valid_screenshot_methods = {
        'mumu12v5': ['auto', 'nemu_ipc'],
        'leidian': ['auto'],
        'custom': ['auto'],
        'dmm': ['windows_native', 'windows_background', 'windows_background_cursor'],
        'playcover': ['macos'],
    }
    if backend.screenshot_impl not in valid_screenshot_methods.get(lc_type, []):
        issues.append(ConfigIssue(
            severity='error',
            field='backend.screenshot_impl',
            message=(
                f"截图方法 '{backend.screenshot_impl}' "
                f"不适用于当前选择的模拟器类型 '{lc_type}'。"
            ),
        ))

    conn = backend.connection
    if isinstance(conn, TcpConnection) and conn._ip_contains_port():
        issues.append(ConfigIssue(
            severity='error',
            field='backend.connection.ip',
            message=(
                f"ADB IP 地址中不应包含端口（当前填了 '{conn.ip}'）。"
                f"请将 IP 与端口分开填写：IP 填 '{conn.ip.split(':')[0]}'，端口填 '{conn.ip.split(':')[1]}'。"
            ),
        ))

    if config.tasks.produce.enabled and not config.tasks.produce.selected_solution_id:
        issues.append(ConfigIssue(
            severity='error',
            field='tasks.produce.enabled',
            message='启用培育时，必须选择培育方案。',
        ))

    if config.tasks.purchase.ap_enabled and not config.tasks.purchase.ap_items:
        issues.append(ConfigIssue(
            severity='error',
            field='tasks.purchase.ap_enabled',
            message='启用AP购买时，AP商店购买物品不能为空。',
        ))

    if config.tasks.purchase.money_enabled and not config.tasks.purchase.money_items:
        issues.append(ConfigIssue(
            severity='error',
            field='tasks.purchase.money_enabled',
            message='启用金币购买时，金币商店购买物品不能为空。',
        ))

    return issues