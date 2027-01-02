from collections import deque
from contextlib import contextmanager
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Iterator, Literal, TextIO

from pydantic import BaseModel

from .safety import (
    GUARDED_TASKS,
    SafetyPolicy,
    SafetyViolationError,
    validate_click,
    validate_produce_data,
    validate_task_ids,
)
from .window import inspect_window, normalize_window

logger = logging.getLogger(__name__)

DeviceTypeName = Literal['dmm', 'mumu12v5']
ScreenshotImplName = Literal[
    'windows_background_cursor',
    'windows_background',
    'windows_native',
    'nemu_ipc',
    'auto',
]
DEFAULT_AGENT_PROFILE = 'agent'
DEFAULT_SOLUTION_NAME = 'Agent Auto Produce'


def resolve_kaa_home() -> Path:
    env_home = os.environ.get('KAA_HOME')
    if env_home:
        candidate = Path(env_home).expanduser().resolve()
        if (candidate / 'kaa').is_dir():
            return candidate
    pkg_root = Path(__file__).resolve().parents[2]
    if (pkg_root / 'kaa').is_dir():
        return pkg_root
    return Path.cwd().resolve()


def ensure_kaa_home() -> Path:
    home = resolve_kaa_home()
    if Path.cwd().resolve() != home:
        os.chdir(home)
    return home


class JobSnapshot(BaseModel):
    running: bool
    kind: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    status: str = 'idle'
    summary: dict[str, object] | None = None
    error: str | None = None
    logs_tail: list[str] = []


class _RingLogHandler(logging.Handler):
    def __init__(self, maxlen: int = 80) -> None:
        super().__init__()
        self.lines: deque[str] = deque(maxlen=maxlen)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.lines.append(self.format(record))
        except Exception:
            pass


def _parse_scenario(value: str):
    from kaa.config.const import HajimeScenario, HifScenario, NiaScenario

    norm = value.strip().lower()
    aliases = {
        'regular': HajimeScenario.REGULAR,
        'pro': HajimeScenario.PRO,
        'master': HajimeScenario.MASTER,
        'hajime_regular': HajimeScenario.REGULAR,
        'hajime_pro': HajimeScenario.PRO,
        'hajime_master': HajimeScenario.MASTER,
        'nia_pro': NiaScenario.PRO,
        'nia_master': NiaScenario.MASTER,
        'hif_qualify': HifScenario.QUALIFY,
        'hif_main': HifScenario.MAIN,
    }
    if norm in aliases:
        return aliases[norm]
    raise ValueError(
        f"Unknown scenario '{value}'. Expected one of: {', '.join(sorted(aliases))}."
    )


def _resolve_idol_query(query: str) -> tuple[str, str]:
    from kaa.db.idol_card import IdolCard

    cards = IdolCard.all()
    stripped = query.strip()
    for card in cards:
        if card.skin_id == stripped or card.id == stripped:
            return card.skin_id, card.name

    q_lower = stripped.lower()
    exact_contains = [
        c for c in cards
        if q_lower in c.name.lower()
        or q_lower in c.character_name.lower()
        or (c.another_name and q_lower in c.another_name.lower())
        or q_lower in c.skin_id.lower()
    ]
    if not exact_contains:
        tokens = [t for t in re.split(r'[\s　/]+', q_lower) if t]
        exact_contains = [
            c for c in cards
            if all(
                tok in c.name.lower()
                or tok in c.character_name.lower()
                or (c.another_name and tok in c.another_name.lower())
                or tok in c.skin_id.lower()
                for tok in tokens
            )
        ]

    if not exact_contains:
        raise ValueError(f"No idol card matching '{query}' found in game.db.")

    non_another = [c for c in exact_contains if not c.is_another]
    picked = non_another[0] if non_another else exact_contains[0]
    return picked.skin_id, picked.name


class AgentBridge:
    def __init__(
        self,
        *,
        profile_name: str = DEFAULT_AGENT_PROFILE,
        device_type: DeviceTypeName | None = None,
        screenshot_impl: ScreenshotImplName | None = None,
        instance_id: str | None = None,
        policy: SafetyPolicy | None = None,
    ) -> None:
        self.home = ensure_kaa_home()
        self.profile_name = profile_name
        self.device_type: DeviceTypeName | None = device_type
        self.screenshot_impl: ScreenshotImplName | None = screenshot_impl
        self.instance_id: str | None = instance_id
        self.policy = policy or SafetyPolicy()
        self._lock = threading.RLock()
        self._job_thread: threading.Thread | None = None
        self._job_stop_event = threading.Event()
        self._job_kaa: object | None = None
        self._job_state = JobSnapshot(running=False)
        self._log_handler = _RingLogHandler(maxlen=120)
        self._log_handler.setFormatter(
            logging.Formatter('%(asctime)s %(levelname)s %(name)s: %(message)s', '%H:%M:%S')
        )

    @staticmethod
    def _discover_mumu_instance_id(preferred: str | None = None) -> str:
        from kotonebot.client.host import Mumu12V5Host

        instances = Mumu12V5Host.list()
        if preferred:
            for inst in instances:
                if str(inst.id) == str(preferred):
                    return str(inst.id)
        for inst in instances:
            if inst.running():
                return str(inst.id)
        if instances:
            return str(instances[0].id)
        return preferred or '0'

    def _ensure_profile(self):
        from kaa.config.base_config import AutoConnection, DmmDevice, MuMu12V5Device
        from kaa.config.store import create_store

        store = create_store(self.home / 'conf')
        if not store.exists(self.profile_name):
            store.create(self.profile_name, exist='ok')
        cfg = store.read(self.profile_name)
        changed = False

        # Resolve effective device type (explicit override > existing profile > dmm)
        current_type = cfg.backend.lifecycle.type
        effective_device: DeviceTypeName = (
            self.device_type
            if self.device_type is not None
            else ('mumu12v5' if current_type == 'mumu12v5' else 'dmm')
        )
        if self.screenshot_impl in ('nemu_ipc', 'auto') and self.device_type is None:
            effective_device = 'mumu12v5'
        elif self.screenshot_impl in ('windows_background_cursor', 'windows_background', 'windows_native') and self.device_type is None:
            effective_device = 'dmm'

        if effective_device == 'mumu12v5':
            cur_id = getattr(cfg.backend.lifecycle, 'instance_id', None) if current_type == 'mumu12v5' else None
            target_id = self.instance_id or cur_id or self._discover_mumu_instance_id()
            if current_type != 'mumu12v5' or getattr(cfg.backend.lifecycle, 'instance_id', None) != target_id:
                cfg.backend.lifecycle = MuMu12V5Device(type='mumu12v5', instance_id=target_id, check_and_start=False)
                changed = True
            if cfg.backend.connection.type != 'auto':
                cfg.backend.connection = AutoConnection(type='auto')
                changed = True
            effective_impl = self.screenshot_impl or (
                cfg.backend.screenshot_impl if cfg.backend.screenshot_impl in ('nemu_ipc', 'auto') else 'nemu_ipc'
            )
            if effective_impl not in ('nemu_ipc', 'auto'):
                effective_impl = 'nemu_ipc'
            if cfg.backend.screenshot_impl != effective_impl:
                cfg.backend.screenshot_impl = effective_impl  # type: ignore[assignment]
                changed = True
        else:
            if current_type != 'dmm':
                cfg.backend.lifecycle = DmmDevice(type='dmm', check_and_start=False)
                changed = True
            effective_impl = self.screenshot_impl or (
                cfg.backend.screenshot_impl
                if cfg.backend.screenshot_impl in ('windows_background_cursor', 'windows_background', 'windows_native')
                else 'windows_background_cursor'
            )
            if effective_impl not in ('windows_background_cursor', 'windows_background', 'windows_native'):
                effective_impl = 'windows_background_cursor'
            if cfg.backend.screenshot_impl != effective_impl:
                cfg.backend.screenshot_impl = effective_impl  # type: ignore[assignment]
                changed = True

        if not self.policy.allow_gacha and cfg.tasks.capsule_toys.enabled:
            cfg.tasks.capsule_toys.enabled = False
            changed = True
        if not self.policy.allow_rare_material_spend and cfg.tasks.upgrade_support_card.enabled:
            cfg.tasks.upgrade_support_card.enabled = False
            changed = True
        if not self.policy.allow_shop_purchase and cfg.tasks.purchase.enabled:
            cfg.tasks.purchase.enabled = False
            changed = True
        if changed:
            store.write(self.profile_name, cfg)
        return store, cfg

    def _make_kaa(self):
        from kaa.main.kaa import Kaa

        store, _ = self._ensure_profile()
        return Kaa(store, profile_name=self.profile_name)

    def _inspect_backend_ready(self, cfg) -> dict[str, object]:
        if cfg.backend.lifecycle.type == 'mumu12v5':
            from kotonebot.client.host import Mumu12V5Host

            inst_id = cfg.backend.lifecycle.instance_id or '0'
            inst = Mumu12V5Host.query(id=inst_id)
            return {
                'device_type': 'mumu12v5',
                'found': inst is not None,
                'running': bool(inst.running()) if inst is not None else False,
                'instance_id': inst_id,
                'name': getattr(inst, 'name', None),
                'adb_port': getattr(inst, 'adb_port', None),
                'screenshot_impl': cfg.backend.screenshot_impl,
            }
        win = inspect_window('gakumas')
        return {
            'device_type': 'dmm',
            'found': bool(win['found']),
            'running': bool(win['found']),
            'window': dict(win),
            'screenshot_impl': cfg.backend.screenshot_impl,
        }

    @contextmanager
    def device_session(self, *, auto_normalize: bool = True) -> Iterator[object]:
        if self._job_state.running:
            raise RuntimeError('A background job is currently running. Wait or call stop_job first.')

        store, cfg = self._ensure_profile()
        if cfg.backend.lifecycle.type == 'dmm':
            info = inspect_window('gakumas')
            if not info['found']:
                raise RuntimeError("Window 'gakumas' not found. Please start gakumas.exe first.")
            if auto_normalize and (info['minimized'] or not info['is_9_16_compatible']):
                normalize_window('gakumas')
        elif cfg.backend.lifecycle.type == 'mumu12v5':
            from kotonebot.client.host import Mumu12V5Host

            inst_id = cfg.backend.lifecycle.instance_id or '0'
            inst = Mumu12V5Host.query(id=inst_id)
            if inst is None or not inst.running():
                raise RuntimeError(f"MuMu12v5 instance '{inst_id}' is not running.")

        from kaa.kaa_context import _set_instance, init as kaa_init
        from kaa.main.kaa import KaaDeviceFactory
        from kotonebot.backend.context import init_context, manual_context

        kaa_init(cfg, self.profile_name, store)
        factory = KaaDeviceFactory()
        raw_dev = factory.create_device_for_config(cfg)
        raw_dev.start()
        try:
            from kotonebot import device as ctx_device

            init_context(target_device=raw_dev, force=True)
            if factory.backend_instance is not None:
                _set_instance(factory.backend_instance)
            ctx = manual_context(screenshot_mode='manual')
            ctx.begin()
            try:
                yield ctx_device
            finally:
                ctx.end()
        finally:
            raw_dev.stop()

    def set_backend_mode(
        self,
        screenshot_impl: ScreenshotImplName | None = None,
        *,
        device_type: DeviceTypeName | None = None,
        instance_id: str | None = None,
    ) -> dict[str, object]:
        with self._lock:
            if device_type is not None:
                self.device_type = device_type
            if screenshot_impl is not None:
                self.screenshot_impl = screenshot_impl
            if instance_id is not None:
                self.instance_id = instance_id
            _, cfg = self._ensure_profile()
            return {
                'profile': self.profile_name,
                'device_type': cfg.backend.lifecycle.type,
                'instance_id': getattr(cfg.backend.lifecycle, 'instance_id', None),
                'screenshot_impl': cfg.backend.screenshot_impl,
            }

    def normalize_game_window(
        self,
        *,
        client_width: int | None = None,
        client_height: int | None = None,
        x: int | None = None,
        y: int | None = None,
    ) -> dict[str, object]:
        info = normalize_window(
            'gakumas',
            client_width=client_width,
            client_height=client_height,
            x=x,
            y=y,
        )
        return dict(info)

    def status(self, *, include_ocr_stats: bool = True) -> dict[str, object]:
        from kaa.config.produce import ProduceSolutionManager
        from kaa.game_data.updater import check_data_integrity

        _, cfg = self._ensure_profile()
        backend_info = self._inspect_backend_ready(cfg)
        solution_summary: dict[str, object] | None = None
        if cfg.tasks.produce.selected_solution_id:
            try:
                sol = ProduceSolutionManager().read(cfg.tasks.produce.selected_solution_id)
                solution_summary = {
                    'id': sol.id,
                    'name': sol.name,
                    'mode': sol.data.mode.value,
                    'idol': sol.data.idol,
                    'auto_set_support_card': sol.data.auto_set_support_card,
                    'auto_set_memory': sol.data.auto_set_memory,
                    'use_note_boost': sol.data.use_note_boost,
                    'use_pt_boost': sol.data.use_pt_boost,
                    'battle_strategy': sol.data.battle_strategy,
                    'prefer_lesson_ap': sol.data.prefer_lesson_ap,
                    'use_ap_drink': sol.data.use_ap_drink,
                    'produce_count': cfg.tasks.produce.produce_count,
                }
            except Exception as e:
                solution_summary = {'error': str(e)}

        result: dict[str, object] = {
            'kaa_home': str(self.home),
            'profile': self.profile_name,
            'device_type': cfg.backend.lifecycle.type,
            'screenshot_impl': cfg.backend.screenshot_impl,
            'game_data_ready': check_data_integrity(),
            'backend': backend_info,
            'window': backend_info.get('window'),
            'safety_policy': self.policy.model_dump(),
            'produce_solution': solution_summary,
            'job': self.job_status(),
            'scene': None,
            'at_home': None,
            'ap': None,
            'jewel': None,
        }

        if not backend_info.get('running') or self._job_state.running:
            return result

        with self._lock, self.device_session() as dev:
            from kaa.tasks import R
            from kaa.tasks.actions.scenes import at_home
            from kaa.tasks.actions.stats import ap as read_ap, jewel as read_jewel
            from kaa.tasks.produce.new.page import ProducePage

            dev.screenshot()
            home_flag = bool(at_home())
            result['at_home'] = home_flag
            if home_flag:
                result['scene'] = 'HOME'
                if include_ocr_stats:
                    ap_val = read_ap()
                    if ap_val is not None:
                        result['ap'] = {
                            'current': ap_val.current,
                            'total': ap_val.total,
                            'next_refresh_seconds': int(ap_val.next_refresh.total_seconds()),
                        }
                    else:
                        ap_items = self._run_ocr_on_current(rect=list(R.Daily.BoxHomeAP.xywh))
                        for item in ap_items:
                            m = re.search(r'(\d+)\s*/\s*(\d+)', str(item['text']))
                            if m:
                                result['ap'] = {
                                    'current': int(m.group(1)),
                                    'total': int(m.group(2)),
                                    'next_refresh_seconds': 0,
                                }
                                break
                    jewel_val = read_jewel()
                    if jewel_val is not None:
                        result['jewel'] = jewel_val
            else:
                scene = ProducePage().check_scene()
                result['scene'] = scene.type.name if scene is not None else 'UNKNOWN'

        return result

    def screenshot(
        self,
        *,
        output_path: str | None = None,
        include_ocr: bool = False,
        rect: list[int] | None = None,
    ) -> dict[str, object]:
        import cv2

        with self._lock, self.device_session() as dev:
            img = dev.screenshot()
            if img is None:
                raise RuntimeError('Failed to capture screenshot from gakumas.')

            h, w = img.shape[:2]
            if output_path is None:
                out_dir = self.home / 'logs' / 'agent_shots'
                out_dir.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]
                target = out_dir / f'shot_{stamp}.png'
            else:
                target = Path(output_path).expanduser().resolve()
                target.parent.mkdir(parents=True, exist_ok=True)

            cv2.imwrite(str(target), img)

            payload: dict[str, object] = {
                'path': str(target),
                'logic_width': int(w),
                'logic_height': int(h),
                'coordinate_space': '720x1280',
            }

            if include_ocr:
                payload['ocr'] = self._run_ocr_on_current(rect=rect)

            return payload

    def _run_ocr_on_current(self, *, rect: list[int] | None = None) -> list[dict[str, object]]:
        from kotonebot import ocr
        from kotonebot.primitives import Rect

        rect_obj = None
        if rect is not None:
            if len(rect) != 4:
                raise ValueError('rect must be [x, y, w, h].')
            rect_obj = Rect(int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))

        results = ocr.ocr(rect=rect_obj)
        items: list[dict[str, object]] = []
        for item in results:
            r = item.rect
            items.append({
                'text': item.text,
                'confidence': round(float(item.confidence), 4),
                'rect': [int(r.x1), int(r.y1), int(r.w), int(r.h)],
                'center': [int(r.center.x), int(r.center.y)],
            })
        items.sort(key=lambda entry: (entry['center'][1], entry['center'][0]))
        return items

    def ocr(self, *, rect: list[int] | None = None) -> dict[str, object]:
        with self._lock, self.device_session() as dev:
            dev.screenshot()
            items = self._run_ocr_on_current(rect=rect)
            return {
                'coordinate_space': '720x1280',
                'count': len(items),
                'items': items,
            }

    def click(
        self,
        x: int,
        y: int,
        *,
        clicks: int = 1,
        interval: float = 0.25,
        verify_safe: bool = True,
    ) -> dict[str, object]:
        with self._lock, self.device_session() as dev:
            if verify_safe:
                from kaa.tasks.actions.scenes import at_home

                dev.screenshot()
                validate_click(x, y, at_home=bool(at_home()), policy=self.policy)
            for idx in range(max(1, clicks)):
                dev.click(int(x), int(y))
                if idx + 1 < clicks and interval > 0:
                    time.sleep(interval)
            return {'clicked': [int(x), int(y)], 'clicks': int(clicks)}

    def swipe(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        *,
        duration: float = 0.5,
    ) -> dict[str, object]:
        with self._lock, self.device_session() as dev:
            dev.screenshot()
            dev.swipe(int(x1), int(y1), int(x2), int(y2), duration=float(duration))
            return {'from': [int(x1), int(y1)], 'to': [int(x2), int(y2)], 'duration': float(duration)}

    def click_text(
        self,
        pattern: str,
        *,
        regex_mode: bool = False,
        rect: list[int] | None = None,
        timeout: float = 3.0,
        clicks: int = 1,
        interval: float = 0.25,
    ) -> dict[str, object]:
        with self._lock, self.device_session() as dev:
            from kaa.tasks.actions.scenes import at_home

            deadline = time.monotonic() + max(0.0, timeout)
            compiled = re.compile(pattern) if regex_mode else None
            while True:
                dev.screenshot()
                items = self._run_ocr_on_current(rect=rect)
                matched = None
                for item in items:
                    text = str(item['text'])
                    if (compiled is not None and compiled.search(text)) or (
                        compiled is None and pattern in text
                    ):
                        matched = item
                        break
                if matched is not None:
                    cx, cy = int(matched['center'][0]), int(matched['center'][1])
                    validate_click(cx, cy, at_home=bool(at_home()), policy=self.policy)
                    for idx in range(max(1, clicks)):
                        dev.click(cx, cy)
                        if idx + 1 < clicks and interval > 0:
                            time.sleep(interval)
                    return {'found': True, 'matched': matched, 'clicks': clicks}
                if time.monotonic() >= deadline:
                    return {'found': False, 'pattern': pattern}
                time.sleep(0.35)

    def batch(self, steps: list[dict[str, object]]) -> dict[str, object]:
        import cv2

        trace: list[dict[str, object]] = []
        with self._lock, self.device_session() as dev:
            from kaa.tasks.actions.scenes import at_home

            for idx, step in enumerate(steps):
                op = str(step.get('op', '')).strip().lower()
                if op == 'click':
                    x = int(step['x'])
                    y = int(step['y'])
                    clicks = int(step.get('clicks', 1))
                    interval = float(step.get('interval', 0.25))
                    dev.screenshot()
                    validate_click(x, y, at_home=bool(at_home()), policy=self.policy)
                    for c_idx in range(max(1, clicks)):
                        dev.click(x, y)
                        if c_idx + 1 < clicks and interval > 0:
                            time.sleep(interval)
                    trace.append({'step': idx, 'op': 'click', 'at': [x, y], 'clicks': clicks})
                elif op == 'swipe':
                    x1, y1 = int(step['x1']), int(step['y1'])
                    x2, y2 = int(step['x2']), int(step['y2'])
                    dur = float(step.get('duration', 0.5))
                    if getattr(dev, 'physical_resolution', None) is None:
                        dev.screenshot()
                    dev.swipe(x1, y1, x2, y2, duration=dur)
                    trace.append({'step': idx, 'op': 'swipe', 'from': [x1, y1], 'to': [x2, y2]})
                elif op == 'wait':
                    sec = float(step.get('seconds', 1.0))
                    time.sleep(max(0.0, sec))
                    trace.append({'step': idx, 'op': 'wait', 'seconds': sec})
                elif op == 'click_text':
                    pattern = str(step['pattern'])
                    regex_mode = bool(step.get('regex', False))
                    timeout = float(step.get('timeout', 3.0))
                    clicks = int(step.get('clicks', 1))
                    rect_val = step.get('rect')
                    rect_list = [int(v) for v in rect_val] if isinstance(rect_val, list) else None
                    deadline = time.monotonic() + max(0.0, timeout)
                    compiled = re.compile(pattern) if regex_mode else None
                    matched = None
                    while True:
                        dev.screenshot()
                        items = self._run_ocr_on_current(rect=rect_list)
                        for item in items:
                            text = str(item['text'])
                            if (compiled is not None and compiled.search(text)) or (
                                compiled is None and pattern in text
                            ):
                                matched = item
                                break
                        if matched is not None or time.monotonic() >= deadline:
                            break
                        time.sleep(0.35)
                    if matched is None:
                        trace.append({'step': idx, 'op': 'click_text', 'found': False, 'pattern': pattern})
                        if bool(step.get('required', False)):
                            break
                    else:
                        cx, cy = int(matched['center'][0]), int(matched['center'][1])
                        validate_click(cx, cy, at_home=bool(at_home()), policy=self.policy)
                        for c_idx in range(max(1, clicks)):
                            dev.click(cx, cy)
                            if c_idx + 1 < clicks:
                                time.sleep(0.25)
                        trace.append({'step': idx, 'op': 'click_text', 'found': True, 'matched': matched})
                elif op == 'screenshot':
                    img = dev.screenshot()
                    out_path = step.get('path')
                    if out_path:
                        target = Path(str(out_path)).expanduser().resolve()
                    else:
                        out_dir = self.home / 'logs' / 'agent_shots'
                        out_dir.mkdir(parents=True, exist_ok=True)
                        stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')[:-3]
                        target = out_dir / f'batch_{stamp}_{idx}.png'
                    target.parent.mkdir(parents=True, exist_ok=True)
                    cv2.imwrite(str(target), img)
                    entry: dict[str, object] = {'step': idx, 'op': 'screenshot', 'path': str(target)}
                    if bool(step.get('include_ocr', False)):
                        entry['ocr'] = self._run_ocr_on_current()
                    trace.append(entry)
                else:
                    raise ValueError(f"Unsupported batch op '{op}' at step {idx}.")
        return {'steps_executed': len(trace), 'trace': trace}

    def goto_home(self) -> dict[str, object]:
        with self._lock, self.device_session() as dev:
            from kaa.tasks.actions.scenes import at_home, goto_home as kaa_goto_home

            dev.screenshot()
            if not at_home():
                kaa_goto_home()
            dev.screenshot()
            return {'at_home': bool(at_home())}

    def list_idols(self, *, query: str = '', limit: int = 20) -> dict[str, object]:
        from kaa.db.idol_card import IdolCard

        cards = IdolCard.all()
        q_lower = query.strip().lower()
        if q_lower:
            tokens = [t for t in re.split(r'[\s　/]+', q_lower) if t]
            cards = [
                c for c in cards
                if all(
                    tok in c.name.lower()
                    or tok in c.character_name.lower()
                    or (c.another_name and tok in c.another_name.lower())
                    or tok in c.skin_id.lower()
                    or tok in c.id.lower()
                    for tok in tokens
                )
            ]
        items = [
            {
                'skin_id': c.skin_id,
                'card_id': c.id,
                'name': c.name,
                'character_name': c.character_name,
                'is_another': c.is_another,
                'another_name': c.another_name,
                'exam_effect_type': c.exam_effect_type.value if c.exam_effect_type else None,
            }
            for c in cards[: max(1, limit)]
        ]
        return {'total_matched': len(cards), 'items': items}

    def list_tasks(self) -> dict[str, object]:
        from kaa.tasks import TASK_CATALOG

        items: list[dict[str, object]] = []
        for spec in TASK_CATALOG.all():
            allowed, reason = self.policy.is_task_allowed(spec.id)
            items.append({
                'id': spec.id,
                'name': spec.name,
                'description': spec.description.strip(),
                'guarded': spec.id in GUARDED_TASKS,
                'allowed_by_policy': allowed,
                'policy_note': reason,
            })
        return {'tasks': items}

    def configure_produce(
        self,
        *,
        idol: str | None = None,
        scenario: str | None = None,
        auto_set_support_card: bool | None = None,
        auto_set_memory: bool | None = None,
        support_card_set: int | None = None,
        memory_set: int | None = None,
        use_note_boost: bool | None = None,
        use_pt_boost: bool | None = None,
        battle_strategy: Literal['bandai', 'expert', 'rl'] | None = None,
        produce_strategy: Literal['normal', 'withdraw_main'] | None = None,
        prefer_lesson_ap: bool | None = None,
        self_study_lesson: Literal['dance', 'visual', 'vocal'] | None = None,
        produce_count: int | None = None,
        use_ap_drink: bool | None = None,
        skip_commu: bool | None = None,
        enable_fever_month: Literal['on', 'off', 'ignore'] | None = None,
    ) -> dict[str, object]:
        from kaa.config.const import HifScenario, ProduceAction, ProduceStrategy
        from kaa.config.produce import ProduceSolutionManager, validate_produce_solution

        with self._lock:
            store, cfg = self._ensure_profile()
            mgr = ProduceSolutionManager()
            sol = None
            if cfg.tasks.produce.selected_solution_id:
                try:
                    sol = mgr.read(cfg.tasks.produce.selected_solution_id)
                except Exception:
                    sol = None
            if sol is None:
                sol = mgr.new(DEFAULT_SOLUTION_NAME)
                sol.data.auto_set_support_card = True
                sol.data.auto_set_memory = True
                sol.data.use_note_boost = True
                sol.data.use_pt_boost = False
                sol.data.prefer_lesson_ap = True
                sol.data.battle_strategy = 'expert'
                sol.data.use_ap_drink = False
                sol.data.skip_commu = True
                sol.data.actions_order = [
                    ProduceAction.RECOMMENDED,
                    ProduceAction.VOCAL,
                    ProduceAction.DANCE,
                    ProduceAction.VISUAL,
                    ProduceAction.ALLOWANCE,
                    ProduceAction.OUTING,
                    ProduceAction.STUDY,
                    ProduceAction.CONSULT,
                    ProduceAction.REST,
                ]

            resolved_idol_name: str | None = None
            if idol is not None:
                skin_id, resolved_idol_name = _resolve_idol_query(idol)
                sol.data.idol = skin_id
            if scenario is not None:
                parsed = _parse_scenario(scenario)
                sol.data.mode = parsed
                if produce_strategy is None:
                    sol.data.produce_strategy = ProduceStrategy.NORMAL
            if produce_strategy is not None:
                sol.data.produce_strategy = (
                    ProduceStrategy.WITHDRAW_MAIN
                    if produce_strategy == 'withdraw_main'
                    else ProduceStrategy.NORMAL
                )
            if auto_set_support_card is not None:
                sol.data.auto_set_support_card = auto_set_support_card
            if auto_set_memory is not None:
                sol.data.auto_set_memory = auto_set_memory
            if support_card_set is not None:
                sol.data.support_card_set = support_card_set
            if memory_set is not None:
                sol.data.memory_set = memory_set
            if use_note_boost is not None:
                sol.data.use_note_boost = use_note_boost
            if use_pt_boost is not None:
                sol.data.use_pt_boost = use_pt_boost
            if battle_strategy is not None:
                sol.data.battle_strategy = battle_strategy
            if prefer_lesson_ap is not None:
                sol.data.prefer_lesson_ap = prefer_lesson_ap
            if self_study_lesson is not None:
                sol.data.self_study_lesson = self_study_lesson
            if use_ap_drink is not None:
                sol.data.use_ap_drink = use_ap_drink
            if skip_commu is not None:
                sol.data.skip_commu = skip_commu

            validate_produce_data(sol.data, self.policy)
            issues = validate_produce_solution(sol)
            if issues:
                raise ValueError(
                    'Invalid produce solution: '
                    + '; '.join(f'{i.field}: {i.message}' for i in issues)
                )

            mgr.save(sol.id, sol)
            cfg.tasks.produce.enabled = True
            cfg.tasks.produce.selected_solution_id = sol.id
            if produce_count is not None:
                if not 1 <= produce_count <= self.policy.max_produce_runs_per_call:
                    raise ValueError(
                        f'produce_count must be between 1 and {self.policy.max_produce_runs_per_call}.'
                    )
                cfg.tasks.produce.produce_count = produce_count
            if enable_fever_month is not None:
                cfg.tasks.produce.enable_fever_month = enable_fever_month
            store.write(self.profile_name, cfg)

            return {
                'solution_id': sol.id,
                'solution_name': sol.name,
                'resolved_idol_name': resolved_idol_name,
                'data': sol.data.model_dump(mode='json'),
                'produce_count': cfg.tasks.produce.produce_count,
                'enable_fever_month': cfg.tasks.produce.enable_fever_month,
            }

    def inspect_produce_battle(self) -> dict[str, object]:
        with self._lock, self.device_session() as dev:
            from kaa.tasks.produce.new.page import ProducePage
            from kaa.tasks.produce.new.play_cards.page import LessonBattleContext

            dev.screenshot()
            scene = ProducePage().check_scene()
            scene_name = scene.type.name if scene is not None else 'UNKNOWN'
            result: dict[str, object] = {
                'scene': scene_name,
                'hud': None,
                'hands': [],
            }
            if scene_name in {'PRACTICE', 'EXAM'}:
                ctx = LessonBattleContext()
                hud = ctx.fetch_all()
                hands = ctx.fetch_hands()
                result['hud'] = {
                    'remaining_turns': hud.remaining_turns,
                    'hp': hud.hp,
                    'genki': hud.genki,
                }
                hand_items: list[dict[str, object]] = []
                for idx, h in enumerate(hands):
                    if h is None:
                        hand_items.append({'index': idx, 'recognized': False})
                        continue
                    card = h.card
                    hand_items.append({
                        'index': idx,
                        'recognized': card is not None,
                        'available': bool(h.available),
                        'name': card.name if card else None,
                        'id': card.id if card else None,
                        'stamina': card.stamina if card else None,
                        'force_stamina': card.force_stamina if card else None,
                        'rect': [int(h.rect.x1), int(h.rect.y1), int(h.rect.w), int(h.rect.h)],
                        'center': [int(h.rect.center.x), int(h.rect.center.y)],
                    })
                result['hands'] = hand_items
            return result

    def step_produce_battle(
        self,
        *,
        card_index: int | None = None,
        strategy: Literal['expert', 'bandai', 'rl'] = 'expert',
    ) -> dict[str, object]:
        with self._lock, self.device_session() as dev:
            from kaa.tasks.produce.new.play_cards.expert_strategy import ExpertSystemStrategy
            from kaa.tasks.produce.new.play_cards.page import LessonBattleContext

            dev.screenshot()
            ctx = LessonBattleContext()
            hands = ctx.fetch_hands()
            if card_index is not None:
                if not 0 <= card_index < len(hands) or hands[card_index] is None:
                    raise ValueError(f'Invalid card_index {card_index}; hand size is {len(hands)}.')
                target = hands[card_index]
                assert target is not None
                ctx.commit(target)
                return {
                    'played_index': card_index,
                    'card_name': target.card.name if target.card else None,
                }

            if strategy == 'expert':
                strat = ExpertSystemStrategy()
                acted = strat.on_action(ctx)
                return {'strategy': 'expert', 'acted': bool(acted)}
            if strategy == 'rl':
                from kaa.tasks.produce.new.play_cards.rl_strategy import OnnxRLStrategy

                strat = OnnxRLStrategy()
                acted = strat.on_action(ctx)
                return {'strategy': 'rl', 'acted': bool(acted)}

            raise ValueError("Only card_index or strategy in ('expert', 'rl') is supported for single-step battle.")

    def _attach_job_logger(self) -> None:
        root = logging.getLogger()
        if self._log_handler not in root.handlers:
            root.addHandler(self._log_handler)

    def _detach_job_logger(self) -> None:
        root = logging.getLogger()
        if self._log_handler in root.handlers:
            root.removeHandler(self._log_handler)

    def job_status(self) -> dict[str, object]:
        self._job_state.logs_tail = list(self._log_handler.lines)[-30:]
        return self._job_state.model_dump()

    def stop_job(self) -> dict[str, object]:
        self._job_stop_event.set()
        kaa_obj = self._job_kaa
        if kaa_obj is not None and hasattr(kaa_obj, 'stop'):
            kaa_obj.stop()
        return {'stopping': True, 'job': self.job_status()}

    def _run_tasks_impl(self, task_ids: list[str]) -> dict[str, object]:
        from kaa.tasks import TASK_CATALOG

        _, cfg = self._ensure_profile()
        if cfg.backend.lifecycle.type == 'dmm':
            info = inspect_window('gakumas')
            if not info['found']:
                raise RuntimeError("Window 'gakumas' not found.")
            if info['minimized'] or not info['is_9_16_compatible']:
                normalize_window('gakumas')

        kaa = self._make_kaa()
        self._job_kaa = kaa
        specs = tuple(TASK_CATALOG.get(tid) for tid in task_ids)
        outcome = kaa.run(specs)
        results = [
            {
                'id': r.task.id,
                'name': r.task.name,
                'status': r.status,
                'error': str(r.error) if r.error else None,
            }
            for r in outcome.results
        ]
        return {
            'reason': outcome.reason,
            'exception': str(outcome.exception) if outcome.exception else None,
            'results': results,
        }

    def run_tasks(
        self,
        task_ids: list[str],
        *,
        async_mode: bool = False,
        override_safety: bool = False,
    ) -> dict[str, object]:
        from kaa.tasks import TASK_CATALOG

        if not task_ids:
            raise ValueError('task_ids must not be empty.')
        available = {spec.id for spec in TASK_CATALOG.all()}
        unknown = [tid for tid in task_ids if tid not in available]
        if unknown:
            raise ValueError(f"Unknown task id(s): {', '.join(unknown)}. Available: {', '.join(sorted(available))}")

        validated = validate_task_ids(task_ids, self.policy, override_safety=override_safety)

        if self._job_state.running:
            raise RuntimeError('Another background job is already running.')

        if not async_mode:
            self._log_handler.lines.clear()
            self._attach_job_logger()
            try:
                summary = self._run_tasks_impl(validated)
                summary['logs_tail'] = list(self._log_handler.lines)[-40:]
                return summary
            finally:
                self._job_kaa = None
                self._detach_job_logger()

        self._job_stop_event.clear()
        self._log_handler.lines.clear()
        self._job_state = JobSnapshot(
            running=True,
            kind=f"tasks:{','.join(validated)}",
            started_at=datetime.now().isoformat(timespec='seconds'),
            status='running',
        )

        def _worker() -> None:
            self._attach_job_logger()
            try:
                summary = self._run_tasks_impl(validated)
                self._job_state.summary = summary
                self._job_state.status = 'failed' if summary.get('exception') else 'completed'
                if summary.get('exception'):
                    self._job_state.error = str(summary['exception'])
            except Exception as e:
                logger.exception('Background task run failed')
                self._job_state.status = 'failed'
                self._job_state.error = str(e)
            finally:
                self._job_state.running = False
                self._job_state.finished_at = datetime.now().isoformat(timespec='seconds')
                self._job_kaa = None
                self._detach_job_logger()

        self._job_thread = threading.Thread(target=_worker, name='kaa-agent-job', daemon=True)
        self._job_thread.start()
        return {'started': True, 'job': self.job_status()}

    def run_produce(
        self,
        *,
        count: int = 1,
        drain_ap: bool = False,
        max_runs: int = 10,
        fallback_regular_on_low_ap: bool = False,
        idol: str | None = None,
        scenario: str | None = None,
        auto_set_support_card: bool | None = None,
        auto_set_memory: bool | None = None,
        use_note_boost: bool | None = None,
        use_pt_boost: bool | None = None,
        battle_strategy: Literal['bandai', 'expert', 'rl'] | None = None,
        produce_strategy: Literal['normal', 'withdraw_main'] | None = None,
        prefer_lesson_ap: bool | None = None,
        use_ap_drink: bool | None = None,
        async_mode: bool = False,
    ) -> dict[str, object]:
        target_count = max_runs if drain_ap else count
        if target_count > self.policy.max_produce_runs_per_call:
            raise SafetyViolationError(
                'max_runs',
                f'Requested {target_count} runs exceeds policy limit {self.policy.max_produce_runs_per_call}.',
            )

        effective_ap_drink = (
            use_ap_drink
            if use_ap_drink is not None
            else (False if not self.policy.allow_ap_drink else None)
        )
        cfg_res = self.configure_produce(
            idol=idol,
            scenario=scenario,
            auto_set_support_card=auto_set_support_card,
            auto_set_memory=auto_set_memory,
            use_note_boost=use_note_boost,
            use_pt_boost=use_pt_boost,
            battle_strategy=battle_strategy,
            produce_strategy=produce_strategy,
            prefer_lesson_ap=prefer_lesson_ap,
            produce_count=target_count,
            use_ap_drink=effective_ap_drink,
        )

        if not fallback_regular_on_low_ap or not drain_ap:
            result = self.run_tasks(['produce'], async_mode=async_mode)
            result['produce_config'] = cfg_res
            return result

        # Drain AP with primary scenario, then if AP >= 15 and < 20, run one hajime_regular pass.
        primary = self.run_tasks(['produce'], async_mode=False)
        fallback_result: dict[str, object] | None = None
        if not self._job_stop_event.is_set():
            st = self.status(include_ocr_stats=True)
            ap_info = st.get('ap')
            if isinstance(ap_info, dict):
                cur_ap = int(ap_info.get('current', 0))
                if 15 <= cur_ap < 20 and cfg_res['data']['mode'] != 'hajime_regular':
                    orig_mode = str(cfg_res['data']['mode'])
                    try:
                        self.configure_produce(scenario='hajime_regular', produce_count=1)
                        fallback_result = self.run_tasks(['produce'], async_mode=False)
                    finally:
                        self.configure_produce(scenario=orig_mode, produce_count=target_count)
        return {
            'produce_config': cfg_res,
            'primary': primary,
            'fallback_regular': fallback_result,
        }

    def update_game_data(self) -> dict[str, object]:
        from kaa.game_data.updater import GameDataUpdater, apply_pending, check_data_integrity

        store, _ = self._ensure_profile()
        updater = GameDataUpdater(store)
        check = updater.check_only()
        if check is None:
            return {'updated': False, 'error': str(updater.last_error), 'ready': check_data_integrity()}
        if check.needs_update:
            updater.download_to_staging(check)
            applied = apply_pending(store)
            return {'updated': True, 'applied': applied, 'ready': check_data_integrity()}
        return {'updated': False, 'already_latest': True, 'ready': check_data_integrity()}


def isolate_json_stdout() -> TextIO:
    """Duplicate OS stdout (fd 1) for pure JSON output and route fd 1 -> stderr (fd 2).

    Prevents native DLLs (such as MuMu12's external_renderer_ipc.dll) from writing
    diagnostic lines to stdout and corrupting CLI JSON or MCP JSON-RPC streams.
    """
    try:
        sys.stdout.flush()
    except Exception:
        pass
    try:
        sys.stderr.flush()
    except Exception:
        pass
    try:
        out_fd = os.dup(1)
        os.dup2(2, 1)
    except OSError:
        return sys.stdout
    out_stream = os.fdopen(out_fd, 'w', encoding='utf-8', errors='replace', buffering=1, closefd=True)
    sys.stdout = sys.stderr
    return out_stream


def dump_json(data: object, *, pretty: bool = True) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2 if pretty else None, default=str)
