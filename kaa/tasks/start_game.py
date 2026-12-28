"""启动游戏，领取登录奖励，直到首页为止"""
import os
import logging

from kotonebot.util import Countdown
from kotonebot.backend.loop import Loop
from kotonebot import task, action, sleep, device, ocr

from kaa.tasks import R
from .actions.loading import loading
from kaa.config import conf
from .actions.scenes import at_home, goto_home
from .actions.commu import handle_unread_commu
from kaa.tasks.common import skip
from kaa.constants import GAME_PACKAGE_NAME, KUYO_PACKAGE_NAME, PLAYCOVER_BUNDLE_ID
from kaa.errors import GameUpdateNeededError, DmmGameLaunchError

logger = logging.getLogger(__name__)

def locate_game_path() -> str | None:
    """自动获取 DMM 版游戏路径（来自本机 dmmgame.cnf）。"""
    logger.info('Locating DMM game path...')
    app_data = os.getenv('APPDATA')
    if not app_data:
        logger.info('APPDATA not found. Location failed.')
        return None
    dmm_config_path = os.path.join(app_data, 'dmmgameplayer5', 'dmmgame.cnf')
    if not os.path.exists(dmm_config_path):
        logger.warning('DMM config does not exist. Location failed.')
        return None
    import json
    with open(dmm_config_path, 'r', encoding='utf-8') as f:
        dmm_config = json.load(f)
    for content in dmm_config.get('contents', []):
        if content.get('productId') == 'gakumas':
            game_path = content.get('detail', {}).get('path')
            if game_path:
                break
    else:
        logger.warning('Game "gakumas" not found in DMM config.')
        return None
    logger.info(f'Game path: {game_path}')
    if game_path:
        game_path = os.path.join(game_path, 'gakumas.exe')
    return game_path


def start_windows_assistant() -> None:
    """通过小助手（kaa 直接调 DMM API）启动游戏。

    使用 DMM launch API 获取启动参数后直接启动游戏进程，
    可选自动检查并更新游戏文件。失败时抛出 DmmGameLaunchError，由调用方回退。
    """
    from kaa.dmm import GAKUMAS_GAME_TYPE, GAKUMAS_PRODUCT_ID
    from kaa.dmm import auth
    from kaa.dmm import errors as dmm_errors
    from kaa.dmm import games, update
    from kaa.events import get_events

    install_dir = games.local_game_dir(GAKUMAS_PRODUCT_ID)
    if install_dir is None:
        raise DmmGameLaunchError(
            '未在 dmmgame.cnf 中找到游戏 gakumas，请确认已通过 DMM 客户端安装游戏。')

    def report_progress(payload: dict) -> None:
        """把更新进度经 kaa.events 上报（由 ProgressBridge 等订阅者展示）。"""
        get_events().emit_task_progress(
            'start_game',
            f"更新游戏文件({payload['phase']})",
            percent=payload['percent'],
            done=payload['done'],
            total=payload['total'],
            speed=payload['speed'],
            speed_text=payload['speedText'],
            size_text=payload['sizeText'],
        )

    try:
        session = auth.create_session(auth.default_token_store())
        if session.get_access_token() is None:
            raise DmmGameLaunchError(
                '尚未登录 DMM。请先通过官方 DMM 客户端登录一次，或在设置的 DMM 区域点击「检查」。')
        session.user_info()
        launch_info = games.launch_game(session, GAKUMAS_PRODUCT_ID, GAKUMAS_GAME_TYPE)

        if conf().dmm.auto_update:
            logger.info('Checking game update...')
            local = games.local_game_info(GAKUMAS_PRODUCT_ID)
            local_version = (local or {}).get('detail', {}).get('version')
            if local_version is None or local_version != launch_info.latest_version:
                logger.info('Updating game files (local=%s latest=%s)...',
                            local_version, launch_info.latest_version)
                changed = update.download_update(
                    session, launch_info.sign or '', launch_info.file_list_url or '',
                    install_dir, progress=update.UpdateProgress(on_update=report_progress))
                logger.info('Updated %d file(s).', len(changed))
                if launch_info.latest_version:
                    games.set_local_version(GAKUMAS_PRODUCT_ID, launch_info.latest_version)
            else:
                logger.info('Game is up to date (%s).', local_version)

        games.start_game_direct(launch_info, install_dir)
    except dmm_errors.DmmApiError as e:
        raise DmmGameLaunchError(f'DMM API 调用失败: {e}') from e
    except DmmGameLaunchError:
        raise
    except Exception as e:
        raise DmmGameLaunchError(f'小助手启动游戏失败: {e}') from e

# TODO: 这个函数功能和 kaa\tasks\actions\scenes.py 中的 goto_home 重复了，后续需要合并
@action('启动游戏.进入首页', screenshot_mode='manual')
def wait_for_home():
    """
    前置条件：游戏已启动\n
    结束状态：游戏首页
    """
    logger.info('Entering home...')
    click_cd = Countdown(1).start()
    should_click = False
    for _ in Loop():
        logger.info('尝试进入/返回主页中...')
        # 首页
        if R.Daily.ButtonHomeCurrent.exists():
            break
        # TAP TO START 画面
        # [screenshots/startup/1.png]
        elif R.Daily.ButonLinkData.exists():
            should_click = True
        elif loading():
            pass
        # 热更新
        # [screenshots/startup/update.png]
        elif R.Common.TextGameUpdate.exists() and R.Common.ButtonConfirm.exists():
            device.click()
        # 本体更新
        # [resources/jp/daily/screenshot_apk_update.png]
        elif ocr.find('アップデート', rect=R.Daily.BoxApkUpdateDialogTitle):
            raise GameUpdateNeededError()
        # 公告
        # [screenshots/startup/announcement1.png]
        elif R.Common.ButtonIconClose.exists():
            device.click()
        # 生日
        # [screenshots/startup/birthday.png]
        elif handle_unread_commu():
            pass
        # 如果已经进入游戏，但是在其他页面，也尝试跳转回主页面
        # 左下角是否有 Home 图标
        elif R.Common.ButtonToolbarHome.exists():
            device.click()
        elif R.Common.ButtonHome.exists():
            device.click()

        if should_click and click_cd.expired():
            skip()
            click_cd.reset()

@action('启动游戏.Android', screenshot_mode='manual')
def android_launch():
    """
    前置条件：-
    结束状态：-
    """
    _device = device.of_android()
    # 如果已经在游戏中，直接返回home
    if _device.current_package() == GAME_PACKAGE_NAME:
        logger.info("Game already started")
        if not at_home():
            logger.info("Not at home, going to home")
            goto_home()
        return
    
    # 如果不在游戏中，启动游戏
    if not conf().tasks.start_game.start_through_kuyo:
        # 直接启动
        _device.launch_app(GAME_PACKAGE_NAME)
    else:
        # 通过Kuyo启动
        if _device.current_package() == KUYO_PACKAGE_NAME:
            logger.warning("Kuyo already started. Auto start game failed.")
            # TODO: Kuyo支持改进
            return
        # 启动kuyo
        _device.launch_app('org.kuyo.game')
        # 点击"加速"
        R.Kuyo.ButtonTab3Speedup.wait(timeout=10).click()
        # Kuyo会延迟加入广告，导致识别后，原位置突然弹出广告，导致进入广告页面
        sleep(2)
        # 点击"K空间启动"
        R.Kuyo.ButtonStartGame.wait(timeout=10).click()

@action('启动游戏.Windows', screenshot_mode='manual')
def windows_launch():
    """
    前置条件：-
    结束状态：游戏窗口出现
    """
    # 处理汉化插件
    if conf().tasks.start_game.disable_gakumas_localify:
        logger.info('Disabling Gakumas Localify...')
        game_path = locate_game_path()
        logger.debug('Game path: %s', game_path)
        if not game_path:
            raise ValueError('Auto-locate DMM game path failed.')
        
        plugin_path = os.path.join(os.path.dirname(game_path), 'version.dll')
        logger.debug('Plugin path: %s', plugin_path)
        if not os.path.exists(plugin_path):
            logger.warning('Gakumas Localify not found. Skipped disable.')
        else:
            dst = plugin_path + '.disabled'
            try:
                # Use os.replace to atomically move and overwrite an existing target on all platforms
                os.replace(plugin_path, dst)
                logger.info('Gakumas Localify disabled.')
            except Exception:
                # Fallback: if replace fails for any reason, try removing an existing dst then rename
                try:
                    if os.path.exists(dst):
                        os.remove(dst)
                    os.rename(plugin_path, dst)
                    logger.info('Gakumas Localify disabled.')
                except Exception as e:
                    logger.exception('Failed to disable Gakumas Localify: %s', e)
    
    from kotonebot.interop.window import WindowManager, WindowQuery

    def _game_window_exists() -> bool:
        return bool(WindowManager.default().find_all(WindowQuery(title='gakumas')))

    if _game_window_exists():
        logger.debug('Game already started.')
        return
    
    if conf().dmm.launch_method == 'assistant':
        logger.info('Starting game via assistant (DMM API) ...')
        try:
            start_windows_assistant()
        except DmmGameLaunchError:
            logger.exception('Assistant launch failed, fallback to DMM launcher...')
            os.startfile('dmmgameplayer://play/GCL/gakumas/cl/win')
    else:
        logger.info('Starting game via DMM launcher...')
        os.startfile('dmmgameplayer://play/GCL/gakumas/cl/win')
    
    # 等待游戏窗口出现
    for _ in Loop(auto_screenshot=False):
        if _game_window_exists():
            logger.debug('Game window found.')
            break
        logger.debug('Waiting for game window...')

@action('启动游戏.macOS', screenshot_mode='manual')
def macos_launch():
    """
    前置条件：-
    结束状态：-
    """
    from kotonebot.client.playcover import Playcover
    app = Playcover.find(PLAYCOVER_BUNDLE_ID)
    if app is None:
        raise ValueError(f'PlayCover app not found: {PLAYCOVER_BUNDLE_ID}')

    if app.running():
        logger.info('Game already started')
        if not at_home():
            logger.info('Not at home, going to home')
            goto_home()
        return

    logger.info('Launching game via PlayCover...')
    app.launch()
    app.wait_available(timeout=120)

@task('启动游戏')
def start_game():
    """
    启动游戏，直到游戏进入首页为止。
    """
    if device.platform == 'android':
        android_launch()
    elif device.platform == 'windows':
        windows_launch()
    elif device.platform == 'macos':
        macos_launch()
    else:
        raise ValueError(f'Unsupported platform: {device.platform}')

    # Android 侧启动后有短暂的横屏
    if device.platform == 'android':
        for l in Loop():
            img = l.screenshot
            if img is None:
                logger.warning('Failed to take screenshot, retrying...')
                sleep(1)
                continue
            h, w = img.shape[:2]
            if w > h:
                logger.info('Waiting for portrait orientation...')
                sleep(5)
            else:
                break

    wait_for_home()

if __name__ == '__main__':
    import logging
    logging.basicConfig(level=logging.INFO, format='[%(asctime)s] [%(levelname)s] [%(name)s] [%(funcName)s] [%(lineno)d] %(message)s')
    logger.setLevel(logging.DEBUG)
    start_game()

