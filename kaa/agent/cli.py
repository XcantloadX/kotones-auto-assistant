import contextlib
import json
import logging
import sys
from typing import Literal, TextIO

import click

from .bridge import AgentBridge, DEFAULT_AGENT_PROFILE, dump_json, isolate_json_stdout
from .safety import SafetyPolicy, SafetyViolationError

_JSON_OUT: TextIO | None = None


def _get_json_out() -> TextIO:
    global _JSON_OUT
    if _JSON_OUT is None:
        _JSON_OUT = isolate_json_stdout()
    return _JSON_OUT


def _setup_stderr_logging(level: str) -> None:
    numeric = getattr(logging, level.upper(), logging.WARNING)
    logging.basicConfig(
        stream=sys.stderr,
        level=numeric,
        format='%(asctime)s %(levelname)s %(name)s: %(message)s',
        datefmt='%H:%M:%S',
        force=True,
    )


def _emit(payload: object, pretty: bool) -> None:
    out = _JSON_OUT if _JSON_OUT is not None else sys.stdout
    out.write(dump_json(payload, pretty=pretty) + '\n')
    out.flush()


def _make_bridge(ctx: click.Context) -> AgentBridge:
    obj = ctx.obj
    policy = SafetyPolicy(
        allow_gacha=obj['allow_gacha'],
        allow_jewel_spend=obj['allow_jewel_spend'],
        allow_rare_material_spend=obj['allow_rare_material_spend'],
        allow_shop_purchase=obj['allow_shop_purchase'],
        allow_ap_drink=obj['allow_ap_drink'],
    )
    return AgentBridge(
        profile_name=obj['profile'],
        device_type=obj['device'],
        screenshot_impl=obj['backend'],
        instance_id=obj['instance_id'],
        policy=policy,
    )


def _run_safely(ctx: click.Context, fn) -> None:
    pretty = bool(ctx.obj['pretty'])
    _get_json_out()
    try:
        with contextlib.redirect_stdout(sys.stderr):
            res = fn()
        _emit({'ok': True, 'data': res}, pretty=pretty)
    except SafetyViolationError as e:
        _emit({'ok': False, 'error_type': 'SafetyViolationError', 'category': e.category, 'error': e.message}, pretty=pretty)
        sys.exit(2)
    except Exception as e:
        _emit({'ok': False, 'error_type': type(e).__name__, 'error': str(e)}, pretty=pretty)
        sys.exit(1)


@click.group(name='agent')
@click.option('--profile', default=DEFAULT_AGENT_PROFILE, help='Kaa profile name (default: agent).')
@click.option(
    '--device',
    type=click.Choice(['dmm', 'mumu12v5']),
    default=None,
    help='Device backend type (default: inherit saved profile).',
)
@click.option(
    '--backend',
    type=click.Choice(['windows_background_cursor', 'windows_background', 'windows_native', 'nemu_ipc', 'auto']),
    default=None,
    help='Capture/input implementation (nemu_ipc for MuMu12 true background; windows_background_cursor for DMM).',
)
@click.option('--instance-id', default=None, help='MuMu12v5 emulator instance ID (default: auto-discover).')
@click.option('--log-level', default='WARNING', help='Stderr log level.')
@click.option('--pretty/--compact', default=True, help='Pretty-print JSON output.')
@click.option('--allow-gacha', is_flag=True, default=False)
@click.option('--allow-jewel-spend', is_flag=True, default=False)
@click.option('--allow-rare-material-spend', is_flag=True, default=False)
@click.option('--allow-shop-purchase', is_flag=True, default=False)
@click.option('--allow-ap-drink', is_flag=True, default=False)
@click.pass_context
def agent_cli(
    ctx: click.Context,
    profile: str,
    device: Literal['dmm', 'mumu12v5'] | None,
    backend: Literal['windows_background_cursor', 'windows_background', 'windows_native', 'nemu_ipc', 'auto'] | None,
    instance_id: str | None,
    log_level: str,
    pretty: bool,
    allow_gacha: bool,
    allow_jewel_spend: bool,
    allow_rare_material_spend: bool,
    allow_shop_purchase: bool,
    allow_ap_drink: bool,
) -> None:
    """AI Agent control surface for Kotone's Auto Assistant (DMM & MuMu12)."""
    _setup_stderr_logging(log_level)
    ctx.ensure_object(dict)
    ctx.obj.update({
        'profile': profile,
        'device': device,
        'backend': backend,
        'instance_id': instance_id,
        'pretty': pretty,
        'allow_gacha': allow_gacha,
        'allow_jewel_spend': allow_jewel_spend,
        'allow_rare_material_spend': allow_rare_material_spend,
        'allow_shop_purchase': allow_shop_purchase,
        'allow_ap_drink': allow_ap_drink,
    })


@agent_cli.command(name='set-backend')
@click.option('--device', 'device_type', type=click.Choice(['dmm', 'mumu12v5']), default=None)
@click.option(
    '--backend',
    'screenshot_impl',
    type=click.Choice(['windows_background_cursor', 'windows_background', 'windows_native', 'nemu_ipc', 'auto']),
    default=None,
)
@click.option('--instance-id', default=None)
@click.pass_context
def set_backend_cmd(
    ctx: click.Context,
    device_type: Literal['dmm', 'mumu12v5'] | None,
    screenshot_impl: Literal['windows_background_cursor', 'windows_background', 'windows_native', 'nemu_ipc', 'auto'] | None,
    instance_id: str | None,
) -> None:
    """Persistently switch agent profile between DMM PC and MuMu12 (nemu_ipc)."""
    bridge = _make_bridge(ctx)
    _run_safely(
        ctx,
        lambda: bridge.set_backend_mode(
            screenshot_impl=screenshot_impl,
            device_type=device_type,
            instance_id=instance_id,
        ),
    )


@agent_cli.command()
@click.option('--no-ocr-stats', is_flag=True, default=False)
@click.pass_context
def status(ctx: click.Context, no_ocr_stats: bool) -> None:
    """Inspect gakumas window, scene, AP/jewels, safety policy, and produce solution."""
    bridge = _make_bridge(ctx)
    _run_safely(ctx, lambda: bridge.status(include_ocr_stats=not no_ocr_stats))


@agent_cli.command(name='normalize-window')
@click.option('--width', type=int, default=None, help='Target client width (default auto 9:16).')
@click.option('--height', type=int, default=None, help='Target client height.')
@click.option('--x', type=int, default=None)
@click.option('--y', type=int, default=None)
@click.pass_context
def normalize_window_cmd(
    ctx: click.Context,
    width: int | None,
    height: int | None,
    x: int | None,
    y: int | None,
) -> None:
    """Resize gakumas window client area to a clean 9:16 aspect ratio without stealing focus."""
    bridge = _make_bridge(ctx)
    _run_safely(ctx, lambda: bridge.normalize_game_window(client_width=width, client_height=height, x=x, y=y))


@agent_cli.command()
@click.option('-o', '--output', default=None, help='PNG destination path.')
@click.option('--ocr', 'include_ocr', is_flag=True, default=False, help='Also return OCR boxes in 720x1280 space.')
@click.pass_context
def screenshot(ctx: click.Context, output: str | None, include_ocr: bool) -> None:
    """Capture a 720x1280 logical screenshot from gakumas."""
    bridge = _make_bridge(ctx)
    _run_safely(ctx, lambda: bridge.screenshot(output_path=output, include_ocr=include_ocr))


@agent_cli.command()
@click.option('--rect', nargs=4, type=int, default=None, help='Optional x y w h in 720x1280 space.')
@click.pass_context
def ocr(ctx: click.Context, rect: tuple[int, int, int, int] | None) -> None:
    """Run RapidOCR on the current 720x1280 gakumas frame."""
    bridge = _make_bridge(ctx)
    rect_list = list(rect) if rect is not None else None
    _run_safely(ctx, lambda: bridge.ocr(rect=rect_list))


@agent_cli.command(name='click')
@click.argument('x', type=int)
@click.argument('y', type=int)
@click.option('--clicks', type=int, default=1)
@click.option('--interval', type=float, default=0.25)
@click.pass_context
def click_cmd(ctx: click.Context, x: int, y: int, clicks: int, interval: float) -> None:
    """Click logical (x, y) in 720x1280 game coordinates."""
    bridge = _make_bridge(ctx)
    _run_safely(ctx, lambda: bridge.click(x, y, clicks=clicks, interval=interval))


@agent_cli.command()
@click.argument('x1', type=int)
@click.argument('y1', type=int)
@click.argument('x2', type=int)
@click.argument('y2', type=int)
@click.option('--duration', type=float, default=0.5)
@click.pass_context
def swipe(ctx: click.Context, x1: int, y1: int, x2: int, y2: int, duration: float) -> None:
    """Swipe in 720x1280 game coordinates."""
    bridge = _make_bridge(ctx)
    _run_safely(ctx, lambda: bridge.swipe(x1, y1, x2, y2, duration=duration))


@agent_cli.command(name='click-text')
@click.argument('pattern')
@click.option('--regex', 'regex_mode', is_flag=True, default=False)
@click.option('--timeout', type=float, default=3.0)
@click.option('--clicks', type=int, default=1)
@click.pass_context
def click_text_cmd(ctx: click.Context, pattern: str, regex_mode: bool, timeout: float, clicks: int) -> None:
    """Locate UI text via OCR and click its center in 720x1280 space."""
    bridge = _make_bridge(ctx)
    _run_safely(ctx, lambda: bridge.click_text(pattern, regex_mode=regex_mode, timeout=timeout, clicks=clicks))


@agent_cli.command()
@click.argument('steps_json')
@click.pass_context
def batch(ctx: click.Context, steps_json: str) -> None:
    """Execute a JSON array of click/swipe/wait/click_text/screenshot actions in one call."""
    bridge = _make_bridge(ctx)
    steps = json.loads(steps_json)
    if not isinstance(steps, list):
        raise click.UsageError('steps_json must be a JSON array.')
    _run_safely(ctx, lambda: bridge.batch(steps))


@agent_cli.command(name='goto-home')
@click.pass_context
def goto_home_cmd(ctx: click.Context) -> None:
    """Navigate back to the Gakumas Home screen."""
    bridge = _make_bridge(ctx)
    _run_safely(ctx, bridge.goto_home)


@agent_cli.command(name='list-idols')
@click.option('-q', '--query', default='', help='Filter idol cards by name, character, or skin_id.')
@click.option('--limit', type=int, default=20)
@click.pass_context
def list_idols_cmd(ctx: click.Context, query: str, limit: int) -> None:
    """Search idol cards in game.db."""
    bridge = _make_bridge(ctx)
    _run_safely(ctx, lambda: bridge.list_idols(query=query, limit=limit))


@agent_cli.command(name='list-tasks')
@click.pass_context
def list_tasks_cmd(ctx: click.Context) -> None:
    """List registered kaa tasks and safety status."""
    bridge = _make_bridge(ctx)
    _run_safely(ctx, bridge.list_tasks)


@agent_cli.command(name='configure-produce')
@click.option('--idol', default=None, help='Idol skin_id or name search query (e.g. 仮装狂騒曲).')
@click.option('--scenario', default=None, help='hajime_regular | hajime_pro | hajime_master | hif_qualify | hif_main')
@click.option('--auto-support/--no-auto-support', default=None)
@click.option('--auto-memory/--no-auto-memory', default=None)
@click.option('--support-set', type=int, default=None)
@click.option('--memory-set', type=int, default=None)
@click.option('--note-boost/--no-note-boost', default=None, help='Enable/disable left boost item (event/note boost).')
@click.option('--pt-boost/--no-pt-boost', default=None, help='Enable/disable right boost item (support Pt boost).')
@click.option('--battle-strategy', type=click.Choice(['expert', 'bandai', 'rl']), default=None)
@click.option('--produce-strategy', type=click.Choice(['normal', 'withdraw_main']), default=None)
@click.option('--prefer-sp/--no-prefer-sp', default=None)
@click.option('--self-study', type=click.Choice(['vocal', 'dance', 'visual']), default=None)
@click.option('--count', type=int, default=None)
@click.option('--fever-month', type=click.Choice(['on', 'off', 'ignore']), default=None)
@click.pass_context
def configure_produce_cmd(
    ctx: click.Context,
    idol: str | None,
    scenario: str | None,
    auto_support: bool | None,
    auto_memory: bool | None,
    support_set: int | None,
    memory_set: int | None,
    note_boost: bool | None,
    pt_boost: bool | None,
    battle_strategy: Literal['expert', 'bandai', 'rl'] | None,
    produce_strategy: Literal['normal', 'withdraw_main'] | None,
    prefer_sp: bool | None,
    self_study: Literal['vocal', 'dance', 'visual'] | None,
    count: int | None,
    fever_month: Literal['on', 'off', 'ignore'] | None,
) -> None:
    """Create or update the agent produce solution."""
    bridge = _make_bridge(ctx)
    _run_safely(
        ctx,
        lambda: bridge.configure_produce(
            idol=idol,
            scenario=scenario,
            auto_set_support_card=auto_support,
            auto_set_memory=auto_memory,
            support_card_set=support_set,
            memory_set=memory_set,
            use_note_boost=note_boost,
            use_pt_boost=pt_boost,
            battle_strategy=battle_strategy,
            produce_strategy=produce_strategy,
            prefer_lesson_ap=prefer_sp,
            self_study_lesson=self_study,
            produce_count=count,
            enable_fever_month=fever_month,
        ),
    )


@agent_cli.command(name='run-tasks')
@click.argument('task_ids', nargs=-1, required=True)
@click.option('--override-safety', is_flag=True, default=False)
@click.pass_context
def run_tasks_cmd(ctx: click.Context, task_ids: tuple[str, ...], override_safety: bool) -> None:
    """Run one or more kaa tasks synchronously."""
    bridge = _make_bridge(ctx)
    _run_safely(ctx, lambda: bridge.run_tasks(list(task_ids), async_mode=False, override_safety=override_safety))


@agent_cli.command(name='run-produce')
@click.option('--count', type=int, default=1)
@click.option('--drain-ap', is_flag=True, default=False, help='Loop produce until AP is insufficient (never uses AP drinks/jewels).')
@click.option('--max-runs', type=int, default=10)
@click.option('--fallback-regular/--no-fallback-regular', default=True, help='When draining AP and 15<=AP<20, run one hajime_regular pass.')
@click.option('--idol', default=None)
@click.option('--scenario', default=None)
@click.option('--note-boost/--no-note-boost', default=None)
@click.option('--pt-boost/--no-pt-boost', default=None)
@click.option('--battle-strategy', type=click.Choice(['expert', 'bandai', 'rl']), default=None)
@click.option('--produce-strategy', type=click.Choice(['normal', 'withdraw_main']), default=None)
@click.option('--prefer-sp/--no-prefer-sp', default=None)
@click.option('--use-ap-drink', is_flag=True, default=False, help='Explicitly allow consuming AP drinks (never jewels) when AP is insufficient.')
@click.pass_context
def run_produce_cmd(
    ctx: click.Context,
    count: int,
    drain_ap: bool,
    max_runs: int,
    fallback_regular: bool,
    idol: str | None,
    scenario: str | None,
    note_boost: bool | None,
    pt_boost: bool | None,
    battle_strategy: Literal['expert', 'bandai', 'rl'] | None,
    produce_strategy: Literal['normal', 'withdraw_main'] | None,
    prefer_sp: bool | None,
    use_ap_drink: bool,
) -> None:
    """Run automated produce loops using Kotone's produce engine."""
    bridge = _make_bridge(ctx)
    if use_ap_drink:
        bridge.policy.allow_ap_drink = True
    _run_safely(
        ctx,
        lambda: bridge.run_produce(
            count=count,
            drain_ap=drain_ap,
            max_runs=max_runs,
            fallback_regular_on_low_ap=fallback_regular,
            idol=idol,
            scenario=scenario,
            use_note_boost=note_boost,
            use_pt_boost=pt_boost,
            battle_strategy=battle_strategy,
            produce_strategy=produce_strategy,
            prefer_lesson_ap=prefer_sp,
            use_ap_drink=True if use_ap_drink else None,
            async_mode=False,
        ),
    )


@agent_cli.command(name='inspect-battle')
@click.pass_context
def inspect_battle_cmd(ctx: click.Context) -> None:
    """Inspect current lesson/exam HUD and recognized hand cards."""
    bridge = _make_bridge(ctx)
    _run_safely(ctx, bridge.inspect_produce_battle)


@agent_cli.command(name='step-battle')
@click.option('--card-index', type=int, default=None)
@click.option('--strategy', type=click.Choice(['expert', 'rl']), default='expert')
@click.pass_context
def step_battle_cmd(ctx: click.Context, card_index: int | None, strategy: Literal['expert', 'rl']) -> None:
    """Play a single battle turn by card index or expert strategy."""
    bridge = _make_bridge(ctx)
    _run_safely(ctx, lambda: bridge.step_produce_battle(card_index=card_index, strategy=strategy))


@agent_cli.command(name='update-game-data')
@click.pass_context
def update_game_data_cmd(ctx: click.Context) -> None:
    """Download/update game.db, sprites, and image DB indexes."""
    bridge = _make_bridge(ctx)
    _run_safely(ctx, bridge.update_game_data)


def main() -> None:
    agent_cli(prog_name='kaa-agent')


if __name__ == '__main__':
    main()
