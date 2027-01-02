import contextlib
import json
import logging
import os
import sys
from typing import Callable, TypedDict

from .bridge import AgentBridge, DEFAULT_AGENT_PROFILE, ScreenshotImplName, dump_json, isolate_json_stdout
from .safety import SafetyPolicy, SafetyViolationError

SERVER_NAME = 'kotones-auto-assistant'
SERVER_VERSION = '2026.12.6-agent'
DEFAULT_PROTOCOL_VERSION = '2025-03-26'


class ToolSpec(TypedDict):
    name: str
    description: str
    inputSchema: dict[str, object]


TOOLS: list[ToolSpec] = [
    {
        'name': 'gakumas_status',
        'description': 'Inspect gakumas.exe window state, 9:16 compatibility, current scene (HOME/PRACTICE/EXAM/etc.), AP & jewel OCR at Home, active produce solution, safety policy, and background job status.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'include_ocr_stats': {'type': 'boolean', 'default': True},
            },
        },
    },
    {
        'name': 'gakumas_normalize_window',
        'description': 'Resize gakumas.exe client area to a clean 9:16 aspect ratio (720x1280 or largest fitting 9:16 size) without stealing window focus.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'client_width': {'type': 'integer'},
                'client_height': {'type': 'integer'},
                'x': {'type': 'integer'},
                'y': {'type': 'integer'},
            },
        },
    },
    {
        'name': 'gakumas_set_backend',
        'description': 'Persistently switch agent device/capture backend between MuMu12 (device_type="mumu12v5", screenshot_impl="nemu_ipc" for 100% cursorless true background) and DMM PC (device_type="dmm", screenshot_impl="windows_background_cursor"|"windows_background"|"windows_native").',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'device_type': {
                    'type': 'string',
                    'enum': ['mumu12v5', 'dmm'],
                },
                'screenshot_impl': {
                    'type': 'string',
                    'enum': ['nemu_ipc', 'auto', 'windows_background_cursor', 'windows_background', 'windows_native'],
                },
                'instance_id': {'type': 'string'},
            },
        },
    },
    {
        'name': 'gakumas_screenshot',
        'description': 'Capture a canonical 720x1280 logical screenshot of gakumas (works in background) and optionally include RapidOCR text boxes with 720x1280 coordinates.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'output_path': {'type': 'string'},
                'include_ocr': {'type': 'boolean', 'default': False},
                'rect': {
                    'type': 'array',
                    'items': {'type': 'integer'},
                    'minItems': 4,
                    'maxItems': 4,
                },
            },
        },
    },
    {
        'name': 'gakumas_ocr',
        'description': 'Run RapidOCR on the current 720x1280 gakumas frame (or optional [x,y,w,h] region) and return recognized texts with bounding boxes and centers.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'rect': {
                    'type': 'array',
                    'items': {'type': 'integer'},
                    'minItems': 4,
                    'maxItems': 4,
                },
            },
        },
    },
    {
        'name': 'gakumas_click',
        'description': 'Click logical (x, y) in 720x1280 gakumas coordinates. Safety policy blocks Home Gacha clicks by default.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'x': {'type': 'integer'},
                'y': {'type': 'integer'},
                'clicks': {'type': 'integer', 'default': 1},
                'interval': {'type': 'number', 'default': 0.25},
            },
            'required': ['x', 'y'],
        },
    },
    {
        'name': 'gakumas_swipe',
        'description': 'Swipe from (x1, y1) to (x2, y2) in 720x1280 gakumas coordinates.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'x1': {'type': 'integer'},
                'y1': {'type': 'integer'},
                'x2': {'type': 'integer'},
                'y2': {'type': 'integer'},
                'duration': {'type': 'number', 'default': 0.5},
            },
            'required': ['x1', 'y1', 'x2', 'y2'],
        },
    },
    {
        'name': 'gakumas_click_text',
        'description': 'Find UI text via RapidOCR (substring or regex) and click its center in 720x1280 space.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'pattern': {'type': 'string'},
                'regex_mode': {'type': 'boolean', 'default': False},
                'timeout': {'type': 'number', 'default': 3.0},
                'clicks': {'type': 'integer', 'default': 1},
                'rect': {
                    'type': 'array',
                    'items': {'type': 'integer'},
                    'minItems': 4,
                    'maxItems': 4,
                },
            },
            'required': ['pattern'],
        },
    },
    {
        'name': 'gakumas_batch',
        'description': 'Execute a batch of low-level actions (click, swipe, wait, click_text, screenshot) in a single call in 720x1280 space.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'steps': {
                    'type': 'array',
                    'items': {'type': 'object'},
                },
            },
            'required': ['steps'],
        },
    },
    {
        'name': 'gakumas_goto_home',
        'description': 'Navigate from the current screen back to the Gakumas Home screen.',
        'inputSchema': {'type': 'object', 'properties': {}},
    },
    {
        'name': 'gakumas_list_idols',
        'description': 'Search P-idol cards in game.db by name, character, or skin_id.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'query': {'type': 'string', 'default': ''},
                'limit': {'type': 'integer', 'default': 20},
            },
        },
    },
    {
        'name': 'gakumas_list_tasks',
        'description': 'List all registered Kotone tasks along with safety guard status.',
        'inputSchema': {'type': 'object', 'properties': {}},
    },
    {
        'name': 'gakumas_configure_produce',
        'description': 'Configure the automated produce solution (idol, scenario, auto decks, note/event boost item, battle strategy, SP priority). Never enables AP drink spending unless safety policy allows.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'idol': {'type': 'string', 'description': 'Exact skin_id or search string like 仮装狂騒曲.'},
                'scenario': {
                    'type': 'string',
                    'enum': ['hajime_regular', 'hajime_pro', 'hajime_master', 'hif_qualify', 'hif_main'],
                },
                'auto_set_support_card': {'type': 'boolean'},
                'auto_set_memory': {'type': 'boolean'},
                'support_card_set': {'type': 'integer'},
                'memory_set': {'type': 'integer'},
                'use_note_boost': {'type': 'boolean'},
                'use_pt_boost': {'type': 'boolean'},
                'battle_strategy': {'type': 'string', 'enum': ['expert', 'bandai']},
                'prefer_lesson_ap': {'type': 'boolean'},
                'self_study_lesson': {'type': 'string', 'enum': ['vocal', 'dance', 'visual']},
                'produce_count': {'type': 'integer'},
                'enable_fever_month': {'type': 'string', 'enum': ['on', 'off', 'ignore']},
            },
        },
    },
    {
        'name': 'gakumas_run_tasks',
        'description': 'Run safe Kotone daily/automation tasks (acquire_activity_funds, acquire_presents, assignment, club_reward, contest, mission_reward, produce). Guarded tasks (capsule_toys, upgrade_support_card, purchase) are blocked by default.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'task_ids': {'type': 'array', 'items': {'type': 'string'}},
                'async_mode': {'type': 'boolean', 'default': True},
                'override_safety': {'type': 'boolean', 'default': False},
            },
            'required': ['task_ids'],
        },
    },
    {
        'name': 'gakumas_run_produce',
        'description': 'Run automated produce sessions via Kotone engine (supports drain_ap=True to keep producing until AP is insufficient, without using AP drinks or jewels).',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'count': {'type': 'integer', 'default': 1},
                'drain_ap': {'type': 'boolean', 'default': False},
                'max_runs': {'type': 'integer', 'default': 10},
                'idol': {'type': 'string'},
                'scenario': {
                    'type': 'string',
                    'enum': ['hajime_regular', 'hajime_pro', 'hajime_master', 'hif_qualify', 'hif_main'],
                },
                'use_note_boost': {'type': 'boolean'},
                'use_pt_boost': {'type': 'boolean'},
                'battle_strategy': {'type': 'string', 'enum': ['expert', 'bandai']},
                'prefer_lesson_ap': {'type': 'boolean'},
                'async_mode': {'type': 'boolean', 'default': True},
            },
        },
    },
    {
        'name': 'gakumas_inspect_battle',
        'description': 'Inspect current lesson/exam HUD (remaining turns, HP, Genki) and recognized hand cards with playability and coordinates.',
        'inputSchema': {'type': 'object', 'properties': {}},
    },
    {
        'name': 'gakumas_step_battle',
        'description': 'Play a single battle turn by hand card_index (0-based) or using Kotone ExpertSystemStrategy.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'card_index': {'type': 'integer'},
                'strategy': {'type': 'string', 'enum': ['expert'], 'default': 'expert'},
            },
        },
    },
    {
        'name': 'gakumas_job_status',
        'description': 'Check status, result summary, and recent logs of the active or last background Kotone job.',
        'inputSchema': {'type': 'object', 'properties': {}},
    },
    {
        'name': 'gakumas_stop_job',
        'description': 'Interrupt the currently running background Kotone job cleanly.',
        'inputSchema': {'type': 'object', 'properties': {}},
    },
]


class StdioMcpServer:
    def __init__(self) -> None:
        self._bridge: AgentBridge | None = None

    def _get_bridge(self) -> AgentBridge:
        if self._bridge is None:
            profile = os.environ.get('KAA_AGENT_PROFILE', DEFAULT_AGENT_PROFILE)
            device_env = os.environ.get('KAA_AGENT_DEVICE', '')
            device_type = device_env if device_env in ('dmm', 'mumu12v5') else None
            backend_env = os.environ.get('KAA_AGENT_BACKEND', '')
            backend: ScreenshotImplName | None = (
                backend_env
                if backend_env in ('windows_background_cursor', 'windows_background', 'windows_native', 'nemu_ipc', 'auto')
                else None
            )
            instance_id = os.environ.get('KAA_AGENT_INSTANCE_ID') or None
            policy = SafetyPolicy(
                allow_gacha=os.environ.get('KAA_ALLOW_GACHA', '').lower() == 'true',
                allow_jewel_spend=os.environ.get('KAA_ALLOW_JEWEL_SPEND', '').lower() == 'true',
                allow_rare_material_spend=os.environ.get('KAA_ALLOW_RARE_MATERIAL', '').lower() == 'true',
                allow_shop_purchase=os.environ.get('KAA_ALLOW_SHOP_PURCHASE', '').lower() == 'true',
                allow_ap_drink=os.environ.get('KAA_ALLOW_AP_DRINK', '').lower() == 'true',
            )
            self._bridge = AgentBridge(
                profile_name=profile,
                device_type=device_type,  # type: ignore[arg-type]
                screenshot_impl=backend,
                instance_id=instance_id,
                policy=policy,
            )
        return self._bridge

    def _dispatch_tool(self, name: str, args: dict[str, object]) -> dict[str, object]:
        bridge = self._get_bridge()
        handlers: dict[str, Callable[[], dict[str, object]]] = {
            'gakumas_status': lambda: bridge.status(
                include_ocr_stats=bool(args.get('include_ocr_stats', True)),
            ),
            'gakumas_normalize_window': lambda: bridge.normalize_game_window(
                client_width=int(args['client_width']) if args.get('client_width') is not None else None,
                client_height=int(args['client_height']) if args.get('client_height') is not None else None,
                x=int(args['x']) if args.get('x') is not None else None,
                y=int(args['y']) if args.get('y') is not None else None,
            ),
            'gakumas_set_backend': lambda: bridge.set_backend_mode(
                str(args['screenshot_impl']) if args.get('screenshot_impl') else None,  # type: ignore[arg-type]
                device_type=str(args['device_type']) if args.get('device_type') else None,  # type: ignore[arg-type]
                instance_id=str(args['instance_id']) if args.get('instance_id') else None,
            ),
            'gakumas_screenshot': lambda: bridge.screenshot(
                output_path=str(args['output_path']) if args.get('output_path') else None,
                include_ocr=bool(args.get('include_ocr', False)),
                rect=[int(v) for v in args['rect']] if isinstance(args.get('rect'), list) else None,
            ),
            'gakumas_ocr': lambda: bridge.ocr(
                rect=[int(v) for v in args['rect']] if isinstance(args.get('rect'), list) else None,
            ),
            'gakumas_click': lambda: bridge.click(
                int(args['x']),
                int(args['y']),
                clicks=int(args.get('clicks', 1)),
                interval=float(args.get('interval', 0.25)),
            ),
            'gakumas_swipe': lambda: bridge.swipe(
                int(args['x1']),
                int(args['y1']),
                int(args['x2']),
                int(args['y2']),
                duration=float(args.get('duration', 0.5)),
            ),
            'gakumas_click_text': lambda: bridge.click_text(
                str(args['pattern']),
                regex_mode=bool(args.get('regex_mode', False)),
                timeout=float(args.get('timeout', 3.0)),
                clicks=int(args.get('clicks', 1)),
                rect=[int(v) for v in args['rect']] if isinstance(args.get('rect'), list) else None,
            ),
            'gakumas_batch': lambda: bridge.batch(list(args['steps'])),  # type: ignore[arg-type]
            'gakumas_goto_home': bridge.goto_home,
            'gakumas_list_idols': lambda: bridge.list_idols(
                query=str(args.get('query', '')),
                limit=int(args.get('limit', 20)),
            ),
            'gakumas_list_tasks': bridge.list_tasks,
            'gakumas_configure_produce': lambda: bridge.configure_produce(
                idol=str(args['idol']) if args.get('idol') is not None else None,
                scenario=str(args['scenario']) if args.get('scenario') is not None else None,
                auto_set_support_card=bool(args['auto_set_support_card']) if args.get('auto_set_support_card') is not None else None,
                auto_set_memory=bool(args['auto_set_memory']) if args.get('auto_set_memory') is not None else None,
                support_card_set=int(args['support_card_set']) if args.get('support_card_set') is not None else None,
                memory_set=int(args['memory_set']) if args.get('memory_set') is not None else None,
                use_note_boost=bool(args['use_note_boost']) if args.get('use_note_boost') is not None else None,
                use_pt_boost=bool(args['use_pt_boost']) if args.get('use_pt_boost') is not None else None,
                battle_strategy=str(args['battle_strategy']) if args.get('battle_strategy') is not None else None,  # type: ignore[arg-type]
                prefer_lesson_ap=bool(args['prefer_lesson_ap']) if args.get('prefer_lesson_ap') is not None else None,
                self_study_lesson=str(args['self_study_lesson']) if args.get('self_study_lesson') is not None else None,  # type: ignore[arg-type]
                produce_count=int(args['produce_count']) if args.get('produce_count') is not None else None,
                enable_fever_month=str(args['enable_fever_month']) if args.get('enable_fever_month') is not None else None,  # type: ignore[arg-type]
            ),
            'gakumas_run_tasks': lambda: bridge.run_tasks(
                [str(t) for t in args['task_ids']],  # type: ignore[union-attr]
                async_mode=bool(args.get('async_mode', True)),
                override_safety=bool(args.get('override_safety', False)),
            ),
            'gakumas_run_produce': lambda: bridge.run_produce(
                count=int(args.get('count', 1)),
                drain_ap=bool(args.get('drain_ap', False)),
                max_runs=int(args.get('max_runs', 10)),
                idol=str(args['idol']) if args.get('idol') is not None else None,
                scenario=str(args['scenario']) if args.get('scenario') is not None else None,
                use_note_boost=bool(args['use_note_boost']) if args.get('use_note_boost') is not None else None,
                use_pt_boost=bool(args['use_pt_boost']) if args.get('use_pt_boost') is not None else None,
                battle_strategy=str(args['battle_strategy']) if args.get('battle_strategy') is not None else None,  # type: ignore[arg-type]
                prefer_lesson_ap=bool(args['prefer_lesson_ap']) if args.get('prefer_lesson_ap') is not None else None,
                async_mode=bool(args.get('async_mode', True)),
            ),
            'gakumas_inspect_battle': bridge.inspect_produce_battle,
            'gakumas_step_battle': lambda: bridge.step_produce_battle(
                card_index=int(args['card_index']) if args.get('card_index') is not None else None,
                strategy=str(args.get('strategy', 'expert')),  # type: ignore[arg-type]
            ),
            'gakumas_job_status': bridge.job_status,
            'gakumas_stop_job': bridge.stop_job,
        }
        handler = handlers.get(name)
        if handler is None:
            raise KeyError(f"Unknown tool '{name}'.")
        return handler()

    def handle_message(self, msg: dict[str, object]) -> dict[str, object] | None:
        method = str(msg.get('method', ''))
        req_id = msg.get('id')
        params_raw = msg.get('params')
        params = params_raw if isinstance(params_raw, dict) else {}

        if method == 'notifications/initialized' or req_id is None:
            return None

        if method == 'initialize':
            client_ver = str(params.get('protocolVersion') or DEFAULT_PROTOCOL_VERSION)
            return {
                'jsonrpc': '2.0',
                'id': req_id,
                'result': {
                    'protocolVersion': client_ver,
                    'capabilities': {'tools': {'listChanged': False}},
                    'serverInfo': {'name': SERVER_NAME, 'version': SERVER_VERSION},
                },
            }

        if method == 'ping':
            return {'jsonrpc': '2.0', 'id': req_id, 'result': {}}

        if method == 'tools/list':
            return {'jsonrpc': '2.0', 'id': req_id, 'result': {'tools': TOOLS}}

        if method == 'tools/call':
            tool_name = str(params.get('name', ''))
            args_raw = params.get('arguments')
            args = args_raw if isinstance(args_raw, dict) else {}
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    data = self._dispatch_tool(tool_name, args)
                return {
                    'jsonrpc': '2.0',
                    'id': req_id,
                    'result': {
                        'content': [{'type': 'text', 'text': dump_json(data, pretty=True)}],
                        'isError': False,
                    },
                }
            except SafetyViolationError as e:
                return {
                    'jsonrpc': '2.0',
                    'id': req_id,
                    'result': {
                        'content': [
                            {
                                'type': 'text',
                                'text': dump_json(
                                    {'error_type': 'SafetyViolationError', 'category': e.category, 'error': e.message},
                                    pretty=True,
                                ),
                            }
                        ],
                        'isError': True,
                    },
                }
            except Exception as e:
                return {
                    'jsonrpc': '2.0',
                    'id': req_id,
                    'result': {
                        'content': [
                            {
                                'type': 'text',
                                'text': dump_json({'error_type': type(e).__name__, 'error': str(e)}, pretty=True),
                            }
                        ],
                        'isError': True,
                    },
                }

        return {
            'jsonrpc': '2.0',
            'id': req_id,
            'error': {'code': -32601, 'message': f'Method not found: {method}'},
        }

    def serve_forever(self) -> None:
        logging.basicConfig(
            stream=sys.stderr,
            level=logging.WARNING,
            format='%(asctime)s %(levelname)s %(name)s: %(message)s',
            datefmt='%H:%M:%S',
            force=True,
        )
        stdout = isolate_json_stdout()
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as e:
                err = {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': f'Parse error: {e}'}}
                stdout.write(json.dumps(err, ensure_ascii=False) + '\n')
                stdout.flush()
                continue
            if not isinstance(msg, dict):
                continue
            resp = self.handle_message(msg)
            if resp is not None:
                stdout.write(json.dumps(resp, ensure_ascii=False) + '\n')
                stdout.flush()


def main() -> None:
    StdioMcpServer().serve_forever()


if __name__ == '__main__':
    main()
