# ruff: noqa: E402
import sys
import logging
import importlib.metadata
from typing import Any, TYPE_CHECKING, cast
from collections.abc import Iterable

from kotonebot.app import RunHandle, RunHooks, RunOutcome, RunRequest, TaskRunner, TaskSpec
from kotonebot.client.device import Device
from kotonebot.client.host import (
    LeidianHost, Mumu12Instance,
    LeidianInstance, CustomInstance
)
from kotonebot.client.host.mumu12_host import Mumu12V5Host
from kotonebot.client.host.protocol import Instance, AdbHostConfig
from kotonebot.app.profile import ProfileStore
from kaa.config.schema import KaaConfig
from kaa.config.shared import KaaSharedSettings
from kotonebot.util import is_windows
from kaa.errors import ElevationRequiredError, WindowsOnlyError
from kaa.constants import PLAYCOVER_BUNDLE_ID

from kaa.tasks import TASK_CATALOG, end_game
from kaa.events import get_events
from kotonebot.errors import UserFriendlyError, UnscalableResolutionError
from kaa.util.error_handler import handle_exception

if is_windows():
    from .dmm_host import DmmHost, DmmInstance
else:
    DmmHost = DmmInstance = None
from kotonebot.primitives.geometry import Size


if TYPE_CHECKING:
    from kaa.config.manager import ConfigManager
    from kaa.util.screen_recorder import ScreenRecorder


logger = logging.getLogger(__name__)


def _is_admin() -> bool:
    import ctypes
    import os

    try:
        return os.getuid() == 0  # type: ignore[attr-defined]
    except AttributeError:
        try:
            return ctypes.windll.shell32.IsUserAnAdmin() != 0
        except Exception:
            return False

def build_resolution_error_message(screen_size: tuple[int, int]) -> str:
    """构造分辨率不兼容时的用户提示文案。

    :param screen_size: 设备实际分辨率 (width, height)。
    :return: 包含实际分辨率与修复指引的文案。
    """
    w, h = screen_size
    return (
        f'游戏窗口尺寸/模拟器分辨率（{w}x{h}）为不支持的分辨率。\n'
        f'请调整尺寸/分辨率为 16:9 或 9:16 的比例（720x1280 最佳）。'
    )


class KaaDeviceFactory:
    def __init__(self):
        self.backend_instance: Instance | None = None

    def __call__(self) -> Device:
        from kaa.kaa_context import conf as get_conf  # noqa: PLC0415
        config = get_conf()
        return self.create_device_for_config(config)

    def create_device_for_config(self, config: KaaConfig) -> Device:
        """为指定配置创建 Device，绕过 ContextVar，供跨线程截图等场景使用。

        与 ``__call__`` 等价，但不依赖 ``kaa_context.conf()`` 的线程局部状态。
        """
        self.target_screenshot_interval = config.backend.target_screenshot_interval

        from kotonebot.runtime import runtime_config
        from kotonebot.client.scaler import PortraitGameScaler
        runtime_config().device.default_scaler_factory = lambda: PortraitGameScaler()
        runtime_config().device.default_logic_resolution = Size(720, 1280)
        self._setup_global_device_conf()
        self.backend_instance = self._get_backend_instance(config)
        self._ensure_instance_running(self.backend_instance, config)
        return self._create_device_impl(self.backend_instance, config)

    def _setup_global_device_conf(self):
        from kotonebot.runtime import runtime_config
        from kotonebot.client.scaler import PortraitGameScaler
        runtime_config().device.default_scaler_factory = lambda: PortraitGameScaler()
        runtime_config().device.default_logic_resolution = Size(720, 1280)

    def _get_backend_instance(self, config: KaaConfig) -> Any:
        """
        根据配置获取或创建 Instance 或 NativeApp。

        :param config: 用户配置对象
        :return: 后端实例或原生应用实例
        """
        from kotonebot.client.host import create_custom
        from kaa.config.base_config import (  # noqa: PLC0415
            MuMu12V5Device, LeidianDevice, DmmDevice, CustomDevice, TcpConnection,
        )
        lc = config.backend.lifecycle
        b_type = lc.type
        logger.info(f'Querying for backend: {b_type}')

        if b_type == 'custom':
            assert isinstance(lc, CustomDevice)
            conn = config.backend.connection
            assert isinstance(conn, TcpConnection)
            if conn._ip_contains_port():
                # IP 字段误填了端口（如 '127.0.0.1:16384'）会导致 ADB 地址拼接
                # 成非法的双端口形式（127.0.0.1:16384:5555），抛出友好错误以便
                # 用户在设置页修正，而不是以晦涩的 AdbError 崩溃。
                host, _, port = conn.ip.partition(':')
                raise UserFriendlyError(
                    f'ADB 连接配置错误：IP 地址中不能包含端口（当前填了 "{conn.ip}"）。'
                    f'请在设置页将「ADB IP 地址」填为 "{host}"，「ADB 端口」填为 "{port}"。'
                )
            exe = lc.emulator_path
            instance = create_custom(
                adb_ip=conn.ip,
                adb_port=conn.port,
                adb_name=None,
                exe_path=exe,
                emulator_args=lc.emulator_args,
            )
            if lc.check_and_start:
                import os
                if exe is None:
                    raise ValueError('Emulator executable path is not set.')
                if not os.path.exists(exe):
                    raise FileNotFoundError(f'Emulator executable not found: {exe}')
            return instance

        elif b_type == 'mumu12v5':
            assert isinstance(lc, MuMu12V5Device)
            if lc.instance_id is None:
                raise ValueError('MuMu12v5 instance ID is not set.')
            instance = Mumu12V5Host.query(id=lc.instance_id)
            if instance is None:
                raise ValueError(f'MuMu12v5 instance not found: {lc.instance_id}')
            return instance

        elif b_type == 'leidian':
            assert isinstance(lc, LeidianDevice)
            if lc.instance_id is None:
                raise ValueError('Leidian instance ID is not set.')
            instance = LeidianHost.query(id=lc.instance_id)
            if instance is None:
                raise ValueError(f'Leidian instance not found: {lc.instance_id}')
            return instance

        elif b_type == 'dmm':
            if not is_windows():
                raise WindowsOnlyError('DMM 版')
            if not _is_admin():
                raise ElevationRequiredError()
            assert DmmHost is not None
            return DmmHost.instance

        elif b_type == 'playcover':
            from kotonebot.util import is_macos
            if not is_macos():
                raise UserFriendlyError('PlayCover 版仅支持 macOS 系统。')
            from kotonebot.client.playcover import Playcover
            app = Playcover.find(PLAYCOVER_BUNDLE_ID)
            if app is None:
                raise ValueError(f'PlayCover app not found: {PLAYCOVER_BUNDLE_ID}')
            return app

        else:
            raise ValueError(f'Unsupported backend type: {b_type}')

    def _ensure_instance_running(self, instance: Any, config: KaaConfig):
        """
        确保 Instance 正在运行。

        :param instance: 后端实例
        :param config: 用户配置对象
        """
        if DmmInstance and isinstance(instance, DmmInstance):
            logger.info('DMM backend does not require startup.')
            return

        from kaa.config.base_config import PlayCoverDevice  # noqa: PLC0415
        lc = config.backend.lifecycle
        if isinstance(lc, PlayCoverDevice):
            return

        if lc.check_and_start and not instance.running():
            logger.info(f'Starting backend "{instance}"...')
            if hasattr(instance, 'launch'):
                instance.launch()
            else:
                instance.start()
            logger.info(f'Waiting for backend "{instance}" to be available...')
            instance.wait_available()
        else:
            logger.info(f'Backend "{instance}" already running or check is disabled.')

    def _create_device_impl(self, instance: Any, config: KaaConfig) -> Device:
        """
        创建设备。
        """
        from kaa.config.base_config import MuMu12V5Device  # noqa: PLC0415
        impl_name = config.backend.screenshot_impl
        lc = config.backend.lifecycle

        if hasattr(instance, "create_device") and impl_name == 'macos':
            return instance.create_device()

        if DmmInstance and isinstance(instance, DmmInstance):
            from kaa.config.base_config import DmmDevice  # noqa: PLC0415
            assert isinstance(lc, DmmDevice)
            from kotonebot.client.host.protocol import MaaWin32HostConfig  # noqa: PLC0415
            from kotonebot.interop.window import WindowQuery  # noqa: PLC0415
            query = WindowQuery(title='gakumas')
            from kotonebot.client.implements import MaaWin32InputMethodEnum, MaaWin32ScreencapMethodEnum
            if impl_name == 'windows_native':
                # 前台挂机：GDI/DXGI 截图 + 抢占式前台输入，要求窗口保持可见。
                host_conf = MaaWin32HostConfig(
                    window_query=query,
                    screencap_method=int(MaaWin32ScreencapMethodEnum.ScreenDC | MaaWin32ScreencapMethodEnum.DXGI_DesktopDup_Window),
                    mouse_method=int(MaaWin32InputMethodEnum.Seize),
                    keyboard_method=int(MaaWin32InputMethodEnum.Seize),
                )
            elif impl_name == 'windows_background':
                # 后台挂机（窗口）：Maa SendMessage 输入，不抢焦点。
                host_conf = MaaWin32HostConfig(
                    window_query=query,
                    mouse_method=MaaWin32InputMethodEnum.SendMessageWithWindowPos,
                    keyboard_method=MaaWin32InputMethodEnum.SendMessage,
                )
            elif impl_name == 'windows_background_cursor':
                # 后台挂机（鼠标）：Maa SendMessage 输入（携带光标位置），不抢焦点。
                host_conf = MaaWin32HostConfig(
                    window_query=query,
                    mouse_method=MaaWin32InputMethodEnum.SendMessageWithCursorPos,
                    keyboard_method=MaaWin32InputMethodEnum.SendMessage,
                )
            else:
                raise ValueError(f"Impl of '{impl_name}' is not supported on DMM.")
            return instance.create_device('maa_win32', host_conf)

        elif isinstance(instance, (CustomInstance, Mumu12Instance, LeidianInstance)):
            if impl_name == 'nemu_ipc' and isinstance(instance, Mumu12Instance):
                assert isinstance(lc, MuMu12V5Device)
                host_conf = AdbHostConfig(timeout=180)
                return instance.create_device(cast(Any, impl_name), host_conf)

            elif impl_name == 'auto':
                # 自动：Maa adb backend，截图/输入方式由 Maa Toolkit 自动选择。
                from kotonebot.client.host.protocol import MaaAdbHostConfig  # noqa: PLC0415
                host_conf = MaaAdbHostConfig(timeout=180)
                return instance.create_device('maa_adb', host_conf)
            else:
                raise ValueError(f"{lc.type} backend does not support implementation '{impl_name}'")
        else:
            raise TypeError(f"Unknown instance type: {type(instance)}")

class _ErrorContext:
    """handle_exception 所需的轻量上下文，不依赖核心运行实体。"""

    def __init__(self, kaa: 'Kaa') -> None:
        self.bot = kaa
        self.has_error = False
        self.last_exception: Exception | None = None

    def stop(self) -> None:
        """请求当前运行中断；无运行时不做任何事。"""
        self.bot.stop()


class Kaa:
    """
    琴音小助手 kaa 主类。由其他 GUI/TUI 调用。

    :param store: 配置 store，由应用入口创建后注入。
    :param profile_name: 指定 profile 名称。传入时跳过配置发现，直接使用该 profile。
    :param config_manager: 已存在的配置管理器（单一所有权）。传入时 Kaa 不再
        自行读盘；为 None 时（CLI 独立使用）内部创建一个。
    """
    def __init__(
        self,
        store: ProfileStore[KaaConfig, KaaSharedSettings],
        profile_name: str | None = None,
        config_manager: 'ConfigManager | None' = None,
    ):
        self._store = store
        self._profile_name = profile_name

        if config_manager is not None:
            self._config_manager = config_manager
            if profile_name is None:
                self._profile_name = config_manager.name
        else:
            self._init_config()

        self.version = importlib.metadata.version('ksaa')

        logger.info('Version: %s', self.version)
        logger.info('Python Version: %s', sys.version)
        logger.info('Python Executable: %s', sys.executable)

        self.factory = KaaDeviceFactory()
        self._recorder: 'ScreenRecorder | None' = None
        self.catalog = TASK_CATALOG
        self.events = get_events()
        self._error_ctx = _ErrorContext(self)
        self._active_handle: RunHandle | None = None
        self.runner = TaskRunner(self._create_device)

    def _init_config(self) -> None:
        """发现 profile 并创建 ConfigManager（单一所有权），注入运行时上下文。"""
        from kaa.config.manager import ConfigManager  # noqa: PLC0415
        from kaa.kaa_context import init  # noqa: PLC0415

        shared = self._store.read_shared()
        name = shared.profiles.last_used
        if not name:
            profiles = self._store.list()
            name = profiles[0] if profiles else 'default'
            self._store.create(name, exist='ok')
            shared.profiles.last_used = name
            self._store.write_shared(shared)

        self._profile_name = name
        self._config_manager = ConfigManager(name, self._store)
        init(self._config_manager.get_config(), name, self._store)
        logger.info("Loaded profile '%s'", name)

    def _create_device(self) -> Device:
        """创建设备并完成运行前初始化。由 runner 在 try 内调用，失败走统一结局。

        注意：本方法在 ``init_context()`` 之前执行，因此不能触碰全局
        ``vars`` / ``device`` 等上下文对象。后端实例的注入放在
        ``on_context_ready`` 钩子里。
        """
        from kotonebot.runtime import runtime_config
        from kaa.tasks.globals import global_interrupt

        logger.info("Initializing Device...")
        device = self.factory()
        if self.factory.backend_instance is None:
            raise RuntimeError('Backend instance was not initialized.')

        # 注册全局 Loop 回调：每次 Loop 迭代前自动处理网络错误等全局弹窗。
        runtime_config().loop.loop_callbacks = [global_interrupt]

        # 启动时预检：截图验证窗口分辨率可缩放，不兼容则友好提示并阻止任务启动。
        self._preflight_resolution(device)
        return device

    def _preflight_resolution(self, device: Device) -> None:
        """启动时用截图验证分辨率可缩放。

        通过实际截图的缩放路径提前暴露 UnscalableResolutionError，以友好
        弹窗提示用户调整窗口/模拟器分辨率，而不是等任务运行到一半才失败。

        若设备或游戏窗口未就绪（无法截图），则跳过预检，交由运行时的
        runner 错误策略兜底。
        """
        try:
            device.start()
        except Exception:
            logger.debug('Resolution preflight skipped: device not ready.', exc_info=True)
            return

        screen_size: tuple[int, int] | None = None
        try:
            device.screenshot()
        except UnscalableResolutionError as e:
            screen_size = cast('tuple[int, int] | None', e.screen_size)
        except Exception:
            # 窗口未就绪等其它异常不视为分辨率问题，静默跳过预检。
            logger.debug('Resolution preflight skipped.', exc_info=True)
            return
        finally:
            try:
                device.stop()
            except Exception:
                logger.debug('Failed to stop device in resolution preflight.', exc_info=True)

        if screen_size is None:
            return

        logger.warning("Incompatible device resolution %dx%d has been detected.",
                       *screen_size)
        # 中止本次运行，错误弹窗由 on_finish 中的统一异常处理负责。
        raise UnscalableResolutionError((720, 1280), screen_size)

    def set_log_level(self, level: int):
        handlers = logging.getLogger().handlers
        if len(handlers) == 0:
            print('Warning: No default handler found.')
        else:
            # 第一个 handler 是默认的 StreamHandler
            handlers[0].setLevel(level)

    @property
    def config(self) -> KaaConfig:
        """当前 profile 的 live 配置。

        仅适合 UI 展示等实时读取场景。运行链路应使用
        ``config_manager.snapshot()`` 固化的快照。
        """
        return self._config_manager.get_config()

    @property
    def config_manager(self) -> 'ConfigManager':
        """当前 profile 的配置管理器（配置唯一所有者）。"""
        return self._config_manager

    @property
    def store(self) -> ProfileStore[KaaConfig, KaaSharedSettings]:
        """当前应用的配置 store。"""
        return self._store

    @property
    def is_running(self) -> bool:
        """当前是否有正在执行的运行。"""
        return self._active_handle is not None and self._active_handle.is_running

    def _make_hooks(self, config: KaaConfig, profile_name: str) -> RunHooks:
        """把 kaa 特有的 Sentry、UI 事件与结束动作映射为只读观察者。"""
        def _on_thread_start() -> None:
            from kaa.kaa_context import init as kaa_init
            kaa_init(config, profile_name, self._store)

        def _on_context_ready() -> None:
            # 此时 runner 已调用 init_context()，可以安全写入全局 vars。
            from kaa.kaa_context import _set_instance
            instance = self.factory.backend_instance
            if instance is None:
                raise RuntimeError('Backend instance was not initialized.')
            _set_instance(instance)

        def _on_task_start(spec: TaskSpec) -> None:
            from kaa.util.telemetry import use_sentry, collect_report_context
            sentry_sdk = use_sentry()
            try:
                for key, value in collect_report_context().items():
                    sentry_sdk.set_tag(key, value)
            except Exception:
                logger.warning('Failed to refresh report context.', exc_info=True)
            self.events.task_status_changed.trigger(spec, 'running')

        def _on_task_finish(result) -> None:
            if result.status == 'failed' and result.error is not None:
                handle_exception(result.error, ctx=self._error_ctx, task=result.task, source='task')
            self.events.task_status_changed.trigger(result.task, 'finished')

        def _on_finish(outcome: RunOutcome) -> None:
            if outcome.exception is not None:
                handle_exception(outcome.exception, ctx=self._error_ctx, task=None, source='runner')
            self._end_game(config)
            self._active_handle = None
            self.events.stopped.trigger(outcome.reason, outcome.exception)

        return RunHooks(
            on_thread_start=_on_thread_start,
            on_context_ready=_on_context_ready,
            on_task_start=_on_task_start,
            on_task_finish=_on_task_finish,
            on_finish=_on_finish,
        )

    def _end_game(self, config: KaaConfig) -> None:
        """运行结束后的应用动作，设备已释放。"""
        end_game()

    def _make_request(self, tasks: Iterable[TaskSpec], config: KaaConfig, profile_name: str) -> RunRequest:
        """构造运行请求。kaa 保持单任务失败后继续跑完其余任务。"""
        return RunRequest(
            tasks=tuple(tasks),
            error_policy='continue',
            target_screenshot_interval=config.backend.target_screenshot_interval,
            hooks=self._make_hooks(config, profile_name),
        )

    def make_request(self, tasks: Iterable[TaskSpec]) -> RunRequest:
        """为指定任务构造运行请求，供外部调度器直接交给 runner。

        使用当前配置的快照，运行期间 UI 修改不影响本次运行。
        """
        return self._make_request(tasks, self._snapshot(), self._profile_name or '')

    def run_all(self) -> RunOutcome:
        """阻塞运行当前配置下启用的任务。"""
        return self.start_all().wait()

    def start_all(self) -> RunHandle:
        """异步运行当前配置下启用的任务。

        先固化配置快照，再用快照解析任务列表，保证任务解析与任务执行
        使用同一份配置（修复"改选项后第一次启动仍用旧配置"的时序问题）。
        """
        config = self._snapshot()
        return self.start(self.catalog.resolve(config), config=config)

    def run(self, tasks: Iterable[TaskSpec], *, config: KaaConfig | None = None) -> RunOutcome:
        """阻塞运行指定任务。"""
        return self.start(tasks, config=config).wait()

    def start(self, tasks: Iterable[TaskSpec], *, config: KaaConfig | None = None) -> RunHandle:
        """异步运行指定任务。

        :param tasks: 有序任务序列。
        :param config: 运行期使用的配置快照；为 None 时从当前 live 配置固化。
            本次运行全程使用该快照，不受运行期间 UI 修改影响。
        :returns: 可控制、可等待的运行句柄。
        """
        if config is None:
            config = self._snapshot()
        assert self._profile_name is not None
        handle = self.runner.start(self._make_request(tasks, config, self._profile_name))
        self._active_handle = handle
        return handle

    def _snapshot(self) -> KaaConfig:
        """固化当前 live 配置为运行快照。"""
        return self._config_manager.snapshot()

    def stop(self) -> None:
        """请求当前运行中断。"""
        if self._active_handle is not None:
            self._active_handle.interrupt()
