import contextvars
from typing import TYPE_CHECKING

from kotonebot.backend.context import vars
from kotonebot.client.host import Instance

if TYPE_CHECKING:
    from kotonebot.app.profile import ProfileStore

    from kaa.config.schema import KaaConfig
    from kaa.config.shared import KaaSharedSettings
    from kaa.config.produce import ProduceSolution
    from kaa.tasks.produce.session import ProduceSession
from kaa.errors import NoProduceSolutionSelectedError

_config_var: contextvars.ContextVar['KaaConfig | None'] = contextvars.ContextVar('kaa_config', default=None)
_config_name_var: contextvars.ContextVar['str | None'] = contextvars.ContextVar('kaa_config_name', default=None)
_store_var: contextvars.ContextVar['ProfileStore[KaaConfig, KaaSharedSettings] | None'] = contextvars.ContextVar('kaa_config_store', default=None)
_produce_session_var: contextvars.ContextVar['ProduceSession | None'] = contextvars.ContextVar('kaa_produce_session', default=None)


def _set_instance(new_instance: Instance) -> None:
    vars.set('instance', new_instance)


def instance() -> Instance:
    return vars.get('instance')


def init(config: 'KaaConfig', name: str, store: 'ProfileStore[KaaConfig, KaaSharedSettings]') -> None:
    """在启动任务前由调度器调用，注入当前 profile 与 store（线程隔离）。"""
    _config_var.set(config)
    _config_name_var.set(name)
    _store_var.set(store)


def conf() -> 'KaaConfig':
    """获取当前线程的 profile 配置。"""
    config = _config_var.get()
    if config is None:
        raise RuntimeError("Config not initialized. Call init() before running tasks.")
    return config


def config_name() -> str | None:
    """获取当前线程的 profile 名称。"""
    return _config_name_var.get()


def store() -> 'ProfileStore[KaaConfig, KaaSharedSettings]':
    """获取当前线程的配置 store。"""
    s = _store_var.get()
    if s is None:
        raise RuntimeError("Config store not initialized. Call init() before running tasks.")
    return s


def init_produce_session(session: 'ProduceSession') -> None:
    """设置当前线程的 produce session。"""
    _produce_session_var.set(session)

def produce_session() -> 'ProduceSession | None':
    """获取当前线程的 produce session。"""
    return _produce_session_var.get()

def clear_produce_session() -> None:
    """清除当前线程的 produce session。"""
    _produce_session_var.set(None)

def save_config() -> None:
    """将当前线程的 profile 写回磁盘。"""
    config = _config_var.get()
    name = _config_name_var.get()
    if config is None or name is None:
        return
    store().write(name, config)


def produce_solution() -> 'ProduceSolution':
    """获取当前培育方案"""
    from kaa.config.produce import ProduceSolutionManager

    id = conf().tasks.produce.selected_solution_id
    if id is None:
        raise NoProduceSolutionSelectedError()
    # TODO: 这里需要缓存，不能每次都从磁盘读取
    return ProduceSolutionManager().read(id)
