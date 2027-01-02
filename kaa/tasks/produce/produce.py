import logging
from typing import Optional

from kaa.config.const import HajimeScenario, HifScenario, ProduceStrategy, Scenario
from kaa.kaa_context import produce_solution, init_produce_session, clear_produce_session
from kaa.tasks.produce.new.strategies.hif_grind import HifGrindStrategy
from kaa.tasks.produce.new.strategies.hif_play import HifPlayStrategy
from kaa.tasks.produce.new.strategies.standard import StandardStrategy
from kaa.tasks.produce.session import ProduceSession, resolve_deck
from kaa.tasks.produce.shared.common import resume_produce_pre
from kaa.tasks.produce.new.controller import ProduceController
from kaa.tasks import R
from kaa.config import conf
from kaa.game_ui import dialog
from ..actions.scenes import at_home, goto_home
from kotonebot.backend.loop import Loop
from kotonebot.util import Countdown
from kaa.game_ui.idols_overview import locate_idol
from kotonebot import device, ocr, task, action, sleep, contains
from kotonebot.primitives import Rect
from kaa.errors import IdolCardNotFoundError, UnsupportedProduceScenarioError
from .prepare import prepare, prepare_hif_main
from kotonebot.errors import UnrecoverableError

logger = logging.getLogger(__name__)


def format_time(seconds):
    minutes = int(seconds // 60)
    seconds = int(seconds % 60)
    return f"{minutes}m {seconds}s"

def unify(arr: list[int]):
    # 先对数组进行排序
    arr.sort()
    result = []
    i = 0
    while i < len(arr):
        # 将当前元素加入结果
        result.append(arr[i])
        # 跳过所有与当前元素相似的元素
        j = i + 1
        while j < len(arr) and abs(arr[j] - arr[i]) <= 10:
            j += 1
        i = j
    return result

@action('选择P偶像', screenshot_mode='manual')
def select_idol(skin_id: str):
    """
    选择目标P偶像

    前置条件：偶像选择页面 1.アイドル選択\n
    结束状态：偶像选择页面 1.アイドル選択\n
    """
    logger.info("Find and select idol: %s", skin_id)
    # 进入总览
    device.screenshot()
    for _ in Loop():
        if not R.Common.ButtonConfirmNoIcon.exists():
            R.Produce.ButtonPIdolOverview.try_click()
        else:
            break
    # 选择偶像
    pos = locate_idol(skin_id)
    if pos is None:
        raise IdolCardNotFoundError(skin_id)
    # 确认
    for _ in Loop():
        if btn_confirm := R.Common.ButtonConfirmNoIcon.find():
            device.click(pos)
            sleep(0.3)
            btn_confirm.click()
        else:
            break

@action('培育开始.编成翻页', screenshot_mode='manual')
def select_set(index: int):
    """
    选择指定编号的支援卡/回忆编成。

    前置条件：STEP 2/3 页面
    结束状态：STEP 2/3 页面

    :param index: 支援卡/回忆编成的编号，从 1 开始。
    """
    def _current():
        numbers = []
        while not numbers:
            device.screenshot()
            numbers = ocr.ocr(rect=R.Produce.BoxSetCountIndicator).squash().numbers()
            if not numbers:
                logger.warning('Failed to get current set number. Retrying...')
                sleep(0.2)
        return numbers[0]

    max_retries = 3
    retry_count = 0

    while retry_count < max_retries:
        current = _current()
        logger.info(f'Navigate to set #{index}. Now at set #{current}.')

        # 计算需要点击的次数
        click_count = abs(index - current)
        if click_count == 0:
            logger.info(f'Already at set #{current}.')
            return
        click_target = R.Produce.PointProduceNextSet if current < index else R.Produce.PointProducePrevSet

        # 点击
        for _ in range(click_count):
            device.click(click_target)
            sleep(0.1)

        # 确认
        final_current = _current()
        if final_current == index:
            logger.info(f'Arrived at set #{final_current}.')
            return
        else:
            retry_count += 1
            logger.warning(f'Failed to navigate to set #{index}. Current set is #{final_current}. Retrying... ({retry_count}/{max_retries})')

    logger.error(f'Failed to navigate to set #{index} after {max_retries} retries.')

@action('继续当前培育', screenshot_mode='manual')
def resume_produce():
    """
    继续当前培育

    前置条件：游戏首页，且当前有进行中培育\n
    结束状态：游戏首页
    """

    scenario, current_week, idol_card = resume_produce_pre()

    session = ProduceSession(idol_card=idol_card, scenario=scenario, is_resumed=True,
        deck=resolve_deck(idol_card))
    init_produce_session(session)
    try:
        if isinstance(scenario, HajimeScenario):
            c = ProduceController(scenario=scenario, strategy=StandardStrategy)
        elif isinstance(scenario, HifScenario):
            strat = (
                HifGrindStrategy
                if produce_solution().data.produce_strategy == ProduceStrategy.WITHDRAW_MAIN
                else HifPlayStrategy
            )
            c = ProduceController(scenario=scenario, strategy=strat)
        else:
            raise UnsupportedProduceScenarioError(scenario, 'NIA')
        c.run()
    finally:
        clear_produce_session()

@action('执行培育', screenshot_mode='manual')
def do_produce(
    idol_skin_id: str,
    scenario: Scenario,
    memory_set_index: Optional[int] = None,
    support_card_set_index: Optional[int] = None,
) -> bool:
    """
    进行培育流程

    前置条件：可导航至首页的任意页面\n
    结束状态：游戏首页\n

    :param memory_set_index: 回忆编成编号。
    :param support_card_set_index: 支援卡编成编号。
    :param idol_skin_id: 要培育的偶像。如果为 None，则使用配置文件中的偶像。
    :param scenario: 培育方案类型。
    :return: 是否因为 AP 不足而跳过本次培育。
    :raises ValueError: 如果 `memory_set_index` 不在 [1, 20] 的范围内。
    """
    if memory_set_index is not None and not 1 <= memory_set_index <= 20:
        raise ValueError('`memory_set_index` must be in range [1, 20].')
    if support_card_set_index is not None and not 1 <= support_card_set_index <= 20:
        raise ValueError('`support_card_set_index` must be in range [1, 20].')

    if not at_home():
        from kaa.tasks.produce.new.page import ProducePage
        from kaa.tasks.produce.new.consts import SceneType
        from kaa.tasks.common import skip

        in_produce_scene = None
        probe_cd = Countdown(sec=5).start()
        for _ in Loop(interval=0.5):
            if at_home():
                break
            device.screenshot()
            cand = ProducePage().check_scene()
            if cand is not None and cand.type != SceneType.LOADING:
                in_produce_scene = cand
                break
            if R.Common.ButtonHome.exists() or R.Common.ButtonToolbarHome.exists():
                break
            skip()
            if probe_cd.expired():
                break
        if in_produce_scene is not None:
            logger.info(
                'Already inside active produce (scene=%s). Resuming directly in-place!',
                in_produce_scene.type.name,
            )
            session = ProduceSession(
                idol_card=idol_skin_id,
                scenario=scenario,
                is_resumed=True,
                deck=resolve_deck(idol_skin_id),
            )
            init_produce_session(session)
            try:
                if isinstance(scenario, HajimeScenario):
                    c = ProduceController(scenario=scenario, strategy=StandardStrategy)
                elif isinstance(scenario, HifScenario):
                    strat = (
                        HifGrindStrategy
                        if produce_solution().data.produce_strategy == ProduceStrategy.WITHDRAW_MAIN
                        else HifPlayStrategy
                    )
                    c = ProduceController(scenario=scenario, strategy=strat)
                else:
                    raise UnsupportedProduceScenarioError(scenario, 'NIA')
                c.run()
            finally:
                clear_produce_session()
            return True
        if not at_home():
            goto_home()

    device.screenshot()
    # 点击培育按钮，然后判断是新开还是再开培育
    for _ in Loop(interval=0.6):
        # 跨端破坏培育提示
        if R.Produce.BreakProduceDialog.Title.exists():
            if R.Produce.BreakProduceDialog.ButtonConfirm.try_click():
                logger.info('Confirmed break produce dialog.')
                continue

        if (
            R.Produce.LogoHajime.exists()
            or R.Produce.LogoNia.exists()
            or R.Produce.LogoHif.exists()
        ): # 新开
            break
        elif R.Produce.ButtonResume.exists():
            # 再开
            resume_produce()
            return True
        # 首页的各种贴脸通知（比如 TRUE END 达成）
        elif dialog.no():
            continue
        else:
            device.click(R.Produce.BoxProduceOngoing)
            sleep(2)

    # 0. 进入培育页面
    logger.info(f'Enter produce page. Scenario: {scenario.value}')
    # 先翻页
    # 剧本顺序：初、NIA、HIF
    if isinstance(scenario, HajimeScenario):
        target_logo = R.Produce.LogoHajime
    elif isinstance(scenario, HifScenario):
        target_logo = R.Produce.LogoHif
    else:
        raise UnsupportedProduceScenarioError(scenario, 'NIA')
    for _ in Loop():
        if target_logo.exists():
            logger.info(f'Found target logo: {target_logo}.')
            break
        if R.Produce.LogoHajime.exists():
            logger.info('Reset to Hajime logo.')
            break
        else:
            device.click(R.Produce.PointPrev)
            sleep(0.5)
    for _ in Loop():
        if target_logo.exists():
            logger.info(f'Found target logo: {target_logo}.')
            break
        else:
            device.click(R.Produce.PointNext)
            sleep(0.5)

    # 然后点击按钮
    if scenario == HajimeScenario.REGULAR:
        target_buttons = [R.Produce.ButtonHajime0Regular, R.Produce.ButtonHajime1Regular]
    elif scenario == HajimeScenario.PRO:
        target_buttons = [R.Produce.ButtonHajime0Pro, R.Produce.ButtonHajime1Pro]
    elif scenario == HajimeScenario.MASTER:
        target_buttons = [R.Produce.ButtonHajime1Master]
    elif scenario == HifScenario.QUALIFY:
        target_buttons = [R.Produce.ButtonHifQualify]
    elif scenario == HifScenario.MAIN:
        target_buttons = [R.Produce.ButtonHifMain]
    else:
        raise UnsupportedProduceScenarioError(scenario, 'NIA')
    find_target_button = lambda: next((b for b in target_buttons if b.find()), None)  # noqa: E731
    result = None
    for _ in Loop():
        # 强化月间处理
        if conf().tasks.produce.enable_fever_month == 'on' and R.Produce.SwitchEventModeOff.exists():
            logger.info('Fever month checked on.')
            device.click()
            sleep(0.5)
        elif conf().tasks.produce.enable_fever_month == 'off' and R.Produce.SwitchEventModeOn.exists():
            logger.info('Fever month checked off.')
            device.click()
            sleep(0.5)
        elif btn := find_target_button():
            btn.click()
        elif R.Produce.Step1.ButtonNext.exists():
            result = True
            break
        elif R.Produce.TextAPInsufficient.exists():
            result = False
            break
    if not result:
        if produce_solution().data.use_ap_drink:
            # [resources/jp\produce\screenshot_no_enough_ap_1.png]
            # [resources/jp\produce\screenshot_no_enough_ap_2.png]
            # [resources/jp\produce\screenshot_no_enough_ap_3.png]
            logger.info('AP insufficient. Try to use AP drink.')
            for _ in Loop(interval=1):
                # Hard jewel-spend guardrail: if confirmation dialog mentions ジュエル, abort immediately.
                if ocr.find(contains('ジュエル'), rect=Rect(60, 250, 600, 650)) is not None and R.Produce.ButtonRefillAP.exists():
                    logger.warning('AP refill dialog mentions ジュエル! Aborting to guarantee zero jewel spend.')
                    R.InProduce.ButtonCancel.try_click()
                    return False
                if R.Produce.ButtonUse.q(enabled=True).try_click():
                    pass
                elif R.Produce.ButtonRefillAP.try_click():
                    pass
                elif btn := find_target_button():
                    btn.click()
                elif R.Produce.TextStepIndicator1.exists():
                    break
        else:
            logger.info('AP insufficient. Exiting produce.')
            R.InProduce.ButtonCancel.wait().click()
            return False

    is_hif_main = scenario == HifScenario.MAIN
    if not is_hif_main:
        prepare()
    else:
        prepare_hif_main()
    R.Produce.Step4.ButtonProduceStart.wait().click()

    # 5. 相关设置弹窗 [screenshots/produce/skip_commu.png]
    cd = Countdown(5).start()
    for _ in Loop():
        if cd.expired():
            break
        device.screenshot()
        if R.Produce.RadioTextSkipCommu.try_click():
            pass
        if R.Common.ButtonConfirmNoIcon.try_click():
            pass
    session = ProduceSession(idol_card=idol_skin_id, scenario=scenario, is_resumed=False,
        deck=resolve_deck(idol_skin_id))
    init_produce_session(session)
    try:
        if isinstance(scenario, HajimeScenario):
            c = ProduceController(scenario=scenario, strategy=StandardStrategy)
        elif isinstance(scenario, HifScenario):
            strat = (
                HifGrindStrategy
                if produce_solution().data.produce_strategy == ProduceStrategy.WITHDRAW_MAIN
                else HifPlayStrategy
            )
            c = ProduceController(scenario=scenario, strategy=strat)
        else:
            raise UnsupportedProduceScenarioError(scenario, 'NIA')
        c.run()
    finally:
        clear_produce_session()
    return True

@task('培育')
def produce():
    """
    培育任务
    """
    import time
    count = conf().tasks.produce.produce_count
    solution = produce_solution()
    idol = solution.data.idol
    memory_set = solution.data.memory_set
    support_card_set = solution.data.support_card_set
    scenario = solution.data.mode
    # 数据验证
    if count < 0:
        logger.warning('培育次数不能小于 0。将跳过本次培育。')
        return
    if isinstance(solution.data.mode, HajimeScenario) and idol is None:
        logger.warning('未设置要培育的偶像。将跳过本次培育。')
        return
    # 业务规则校验（如编成未配置等），以友好提示替代运行时崩溃
    from kaa.config.produce import validate_produce_solution
    config_issues = validate_produce_solution(solution)
    if config_issues:
        raise UnrecoverableError(f'配置有误：{config_issues}')

    for i in range(count):
        start_time = time.time()
        memory_set_to_use = memory_set
        support_card_set_to_use = support_card_set
        logger.info(
            f'Produce start with: '
            f'idol: {idol}, scenario: {scenario.value}, memory_set: #{memory_set_to_use}, support_card_set: #{support_card_set_to_use}'
        )
        if not do_produce(idol, scenario, memory_set_to_use, support_card_set_to_use):
            logger.info('AP 不足，跳过了 %d 次培育。', count - i)
            logger.info('%d produce(s) skipped because of insufficient AP.', count - i)
            break
        end_time = time.time()
        logger.info(f"Produce time used: {format_time(end_time - start_time)}")

if __name__ == '__main__':
    import logging
    logging.basicConfig(level=logging.INFO, format='[%(asctime)s] [%(levelname)s] [%(name)s] [%(funcName)s] [%(lineno)d] %(message)s')
    logging.getLogger('kotonebot').setLevel(logging.DEBUG)
    logger.setLevel(logging.DEBUG)
    from kotonebot.backend.context import init_context
    from kaa.common import KaaConfig
    from kaa.main import Kaa

    conf().tasks.produce.enabled = True
    conf().tasks.produce.produce_count = 3
    conf().tasks.produce.enable_fever_month = 'ignore'
    produce_solution().data.mode = HajimeScenario.PRO
    # produce_solution().data.idol = 'i_card-skin-hski-3-002'
    # produce_solution().data.memory_set = 1
    # produce_solution().data.auto_set_memory = True
    # do_produce(PIdol.月村手毬_初声, 'pro', 5)
    produce()
    # a()
    # select_idol()
    # select_set(10)
    # manual_context().begin()
    # print(ocr.ocr(rect=R.Produce.BoxSetCountIndicator).squash().numbers())
