from typing import Callable, NamedTuple, Literal

import cv2
from cv2.typing import MatLike

from kaa.db.auto_eval import get_drink_effects
from kaa.db.constants import ProduceExamEffectType
from kaa.db.drink import Drink
from kaa.game_ui.drinks_overview import locate_all_drinks_in_3_drink_slots
from kaa.tasks import R
from kaa.tasks.common import skip
from kaa.config import conf
from kaa.game_ui import dialog
from kaa.tasks.produce.shared.common import acquisition_date_change_dialog
from kaa.tasks.produce.new.play_cards.strategy import AbstractBattleStrategy
from kotonebot.primitives import RectTuple, Rect
from kotonebot import action, Interval, Countdown, device, image, sleep, ocr, contains, use_screenshot, color
from kotonebot.backend.loop import Loop
from kotonebot import logging
from kotonebot.core import AnyOf

class SkillCard(NamedTuple):
    available: bool
    rect: Rect

class CardPosInfo(NamedTuple):
    x: int
    y: int
    w: int
    h: int
    type: Literal[0, 1, 2, 3, 4, 10] # 0~4=卡片下标，10=SKIP

class CardDetectResult(NamedTuple):
    type: int
    """
    点击的卡片类型。

    0=第一张卡片，1=第二张卡片，2=第三张卡片，3=第四张卡片，10=SKIP。
    """
    score: float
    """总分数"""
    left_score: float
    """左边分数"""
    right_score: float
    """右边分数"""
    top_score: float
    """上边分数"""
    bottom_score: float
    """下边分数"""
    rect: Rect

logger = logging.getLogger(__name__)

# TODO: 硬编码。需要想办法移动到资源文件中
CARD_SIZE = (192, 252) # 卡片大小 w, h
CARD_Y = 883 # 卡片 Y 坐标
# 只有一张卡的情况
CARD_START_X_1 = 264
CARD_DELTA_X_1 = 0
# 两张卡的情况
CARD_START_X_2 = 156 # 第一张卡的起始 X
CARD_DELTA_X_2 = 24 # 间隔距离 = card_x_2 - card_x_1 - card_width
# 三张卡的情况
CARD_START_X_3 = 47
CARD_DELTA_X_3 = 25
# 四张卡的情况
CARD_START_X_4 = 17
CARD_DELTA_X_4 = -27
# 五张卡的情况
CARD_START_X_5 = 17
CARD_DELTA_X_5 = -68
# SKIP 按钮
SKIP_CARD_BUTTON = CardPosInfo(621, 739, 85, 85, 10)


def calc_card_position(card_count: int):
    w, h = CARD_SIZE
    if card_count == 1:
        result = [
            CardPosInfo(x=CARD_START_X_1, y=CARD_Y, w=w, h=h, type=0)
        ]
    elif card_count == 2:
        delta = CARD_DELTA_X_2 + w
        result = [
            CardPosInfo(x=CARD_START_X_2, y=CARD_Y, w=w, h=h, type=0),
            CardPosInfo(x=CARD_START_X_2 + delta, y=CARD_Y, w=w, h=h, type=1),
        ]
    elif card_count == 3:
        delta = CARD_DELTA_X_3 + w
        result = [
            CardPosInfo(x=CARD_START_X_3, y=CARD_Y, w=w, h=h, type=0),
            CardPosInfo(x=CARD_START_X_3 + delta, y=CARD_Y, w=w, h=h, type=1),
            CardPosInfo(x=CARD_START_X_3 + delta * 2, y=CARD_Y, w=w, h=h, type=2),
        ]
    elif card_count == 4:
        delta = CARD_DELTA_X_4 + w
        result = [
            CardPosInfo(x=CARD_START_X_4, y=CARD_Y, w=w, h=h, type=0),
            CardPosInfo(x=CARD_START_X_4 + delta, y=CARD_Y, w=w, h=h, type=1),
            CardPosInfo(x=CARD_START_X_4 + delta * 2, y=CARD_Y, w=w, h=h, type=2),
            CardPosInfo(x=CARD_START_X_4 + delta * 3, y=CARD_Y, w=w, h=h, type=3),
        ]
    elif card_count == 5:
        delta = CARD_DELTA_X_5 + w
        result = [
            CardPosInfo(x=CARD_START_X_5, y=CARD_Y, w=w, h=h, type=0),
            CardPosInfo(x=CARD_START_X_5 + delta, y=CARD_Y, w=w, h=h, type=1),
            CardPosInfo(x=CARD_START_X_5 + delta * 2, y=CARD_Y, w=w, h=h, type=2),
            CardPosInfo(x=CARD_START_X_5 + delta * 3, y=CARD_Y, w=w, h=h, type=3),
            CardPosInfo(x=CARD_START_X_5 + delta * 4, y=CARD_Y, w=w, h=h, type=4),
        ]
    else:
        raise ValueError(f'不支持 {card_count} 张手牌')
    return result

def should_use_drink_now(
    drink: Drink,
    *,
    remaining_turns: int | None,
    hp: int | None,
    playable_count: int = 3,
    has_active_card: bool = True,
) -> bool:
    """Data-driven in-battle P-drink timing advisor backed by ProduceDrinkEffect in game.db.

    Prevents wasting burst/nuke/double-cast/heal drinks on Turn 1 while ensuring
    permanent setup drinks fire immediately and no drink is left unspent on Turn 1 remaining.
    """
    if remaining_turns is None:
        return True
    if remaining_turns <= 1:
        return True

    effects = get_drink_effects(drink.id)
    if not effects:
        return True

    etypes = {e.effect_type for e in effects if e.effect_type is not None}
    hp_cost_risk = (
        ProduceExamEffectType.ExamStaminaReduceFix in etypes
        or ProduceExamEffectType.ExamStaminaReduce in etypes
    )
    if hp_cost_risk and hp is not None and hp <= 4 and remaining_turns > 1:
        return False

    # 1. Double-cast next Active card (特製ハツボシエキス): hold for late burst with an Active card in hand
    if ProduceExamEffectType.ExamCardSearchEffectPlayCountBuff in etypes:
        return remaining_turns <= 3 and has_active_card

    # 2. Final-turn / late-turn percentage nuke or flat lesson score (おしゃれハーブティー / 初星水)
    if (
        ProduceExamEffectType.ExamLessonDependExamReview in etypes
        or ProduceExamEffectType.ExamLessonDependBlock in etypes
        or ProduceExamEffectType.ExamLessonDependParameterBuff in etypes
        or ProduceExamEffectType.ExamLesson in etypes
    ):
        return remaining_turns <= 2

    # 3. 絶好調 drinks (スタミナ爆発ドリンク 1T / 初星ブーストエナジー 2T): hold for final burst window
    if ProduceExamEffectType.ExamParameterBuffMultiplePerTurn in etypes:
        max_turn = max(
            (int(e.effect_turn or 1) for e in effects if e.effect_type == ProduceExamEffectType.ExamParameterBuffMultiplePerTurn),
            default=1,
        )
        return remaining_turns <= max(2, max_turn)

    # 4. Multi-turn score multiplier drinks:
    #    - センブリソーダ (5T + draw enchant): use early/mid so all 5 draw turns trigger!
    #    - ブーストエキス (3T +30%): hold until final 3 turns!
    if ProduceExamEffectType.ExamLessonValueMultiple in etypes:
        if ProduceExamEffectType.ExamCardDraw in etypes or ProduceExamEffectType.ExamStatusEnchant in etypes:
            return remaining_turns >= 3
        max_turn = max(
            (int(e.effect_turn or 3) for e in effects if e.effect_type == ProduceExamEffectType.ExamLessonValueMultiple),
            default=3,
        )
        return remaining_turns <= max_turn

    # 5. Extra playable action (初星ホエイプロテイン): save for mid/late turn with 2+ playable cards
    if ProduceExamEffectType.ExamPlayableValueAdd in etypes:
        return remaining_turns <= 4 and playable_count >= 2

    # 6. Pure HP recovery (リカバリドリンク): wait until HP is actually missing
    if etypes == {ProduceExamEffectType.ExamStaminaRecoverFix}:
        return (hp is not None and hp <= 12) or remaining_turns <= 2

    # 7. Hand refresh + small heal (ミックススムージー): hold until HP low or late turn
    if ProduceExamEffectType.ExamHandGraveCountCardDraw in etypes:
        return (hp is not None and hp <= 14) or remaining_turns <= 2

    # 8. Permanent enchants (厳選初星ティー/ブレンド/マキアート/チャイ), ExtraTurn (初星湯),
    #    CardGen (初星スペシャル青汁/X), base buffs (ルイボス/コーヒー/ビタミン/漢方/etc.): use early!
    return True


@action('打牌', screenshot_mode='manual')
def do_cards(
        is_exam: bool,
        threshold_predicate: Callable[[int, CardDetectResult], bool],
        end_predicate: Callable[[], bool],
        *,
        battle_strategy: AbstractBattleStrategy | None = None,
    ):
    """
    循环打出推荐卡，直到考试/练习结束

    前置条件：考试/练习页面\n
    结束状态：考试/练习结束的一瞬间

    :param is_exam: 是否是考试
    :param threshold_predicate: 推荐卡检测阈值判断函数
    :param end_predicate: 结束条件判断函数
    """
    timeout_cd = Countdown(sec=conf().tasks.produce.produce_timeout_cd).start() # 推荐卡检测超时计时器
    break_cd = Countdown(sec=5) # 满足结束条件计时器
    no_card_cd = Countdown(sec=4) # 无手牌计时器
    detect_card_count_cd = Countdown(sec=4).start() # 刷新检测手牌数量间隔
    tries = 1
    card_count = -1
    timeout_card_id = 1 # timeout时，选择的卡的编号
                        # 每次选择后会自增；若成功打出，则重置为1；如果全不无法选中，那么预测系统应该会选择空过本回合，不用考虑

    enable_drink: bool = is_exam # 避免耦合
    drinks_list: list[tuple[Drink, RectTuple]] | None = None
    drink_selected_idx: int = -1 # 此索引指向drinks_list
    drink_retries = 0
    DRINK_MAX_RETRIES = 5
    drink_hold_cd = Countdown(sec=2.5)

    def try_battle_strategy() -> bool:
        if battle_strategy is None:
            return False
        try:
            from kaa.tasks.produce.new.play_cards.page import LessonBattleContext
            ctx = LessonBattleContext()
            handled = battle_strategy.on_action(ctx)
            if not handled:
                return False
            return True
        except Exception:
            logger.exception('Battle strategy execution failed, fallback to recommended card detection.')
            return False

    for _ in Loop(interval=1/30):
        skip()
        img = device.screenshot()

        # 技能卡自选移动对话框
        if R.InProduce.IconTitleSkillCardMove.exists():
            if handle_skill_card_move():
                sleep(4)  # 等待卡片刷新
                continue
        # 饮品详细对话框（需要在 ButtonIconCheckMark 之前，因为ButtonUse也是√）
        if R.InProduce.ButtonUse.try_click():
            if enable_drink and drinks_list is not None:
                if drink_selected_idx < 0 or drink_selected_idx >= len(drinks_list):
                    logger.warning('`drink_selected_idx` dismatches, internal error!')
                else:
                    used_drink = drinks_list.pop(drink_selected_idx)[0]
                    drink_selected_idx = -1 # Reset
                    drink_retries = 0 # 逻辑正常运作，重置drink_retries
                    logger.info('Used selected drink: %s.', used_drink.name)
                    if (
                        battle_strategy is not None
                        and hasattr(battle_strategy, 'notify_double_cast_drink')
                        and any(
                            e.effect_type == ProduceExamEffectType.ExamCardSearchEffectPlayCountBuff
                            for e in get_drink_effects(used_drink.id)
                        )
                    ):
                        battle_strategy.notify_double_cast_drink()
                    sleep(3) # 饮品动画
                    img = device.screenshot()
                    drinks_list = locate_all_drinks_in_3_drink_slots(img)
                    logger.info("Rematched %d drinks. Detailed: %s", len(drinks_list), str(drinks_list))
            else:
                logger.warning('Unexpected use drink dialog.')
            continue
        # 技能卡效果无法发动对话框（同时检测对话框标题与确认按钮，避免单一按钮误触）
        # 参考：R.Common.TextGameUpdate.exists() and R.Common.ButtonConfirm.exists() / R.InProduce.DialogCardChangeConfirm
        if R.InProduce.DialogSkillCardUseConfirm.Title.exists() and R.InProduce.DialogSkillCardUseConfirm.ButtonConfirm.exists():
            if R.InProduce.DialogSkillCardUseConfirm.ButtonConfirm.try_click():
                logger.info("Skill card use confirm dialog detected")
                sleep(4)  # 等待卡片刷新
                continue

        # 匹配饮品
        # - 顺序应该在对话框检测之后、卡片更新之前
        # 考试时，初始化饮料
        if enable_drink and drinks_list is None:
            drinks_list = locate_all_drinks_in_3_drink_slots(img)
            logger.info("Matched %d drinks. Detailed: %s", len(drinks_list), str(drinks_list))
        # 考试时，按剩余回合 / 体力 / 手牌智能决定是否饮用饮品（避免 Turn 1 浪费核弹/倍伤/回血饮料）
        if enable_drink and drinks_list is not None and len(drinks_list) > 0 and (
            not drink_hold_cd.started or drink_hold_cd.expired()
        ):
            # 过滤掉无法一键使用的饮品（如需要弹窗选卡的饮品）
            drinks_list = [
                pair for pair in drinks_list
                if pair[0].name in Drink.ordinary_drinks_name()
            ]
            if drinks_list:
                from kaa.tasks.produce.new.play_cards.page import LessonBattleContext

                drink_ctx = LessonBattleContext()
                cur_turns = drink_ctx.fetch_remaining_turns()
                cur_hp = drink_ctx.fetch_hp()
                cur_playable = card_count if card_count > 0 else 3
                has_active = True
                # Only scan hand categories if we hold a double-cast Active drink (特製ハツボシエキス)
                if any(
                    any(
                        e.effect_type == ProduceExamEffectType.ExamCardSearchEffectPlayCountBuff
                        for e in get_drink_effects(pair[0].id)
                    )
                    for pair in drinks_list
                ) and (cur_turns is not None and 1 < cur_turns <= 3):
                    try:
                        hand_objs = drink_ctx.fetch_hands() or []
                        playable_objs = [h for h in hand_objs if h is not None and h.available and h.card is not None]
                        cur_playable = len(playable_objs)
                        has_active = any(
                            h.card.category == 'ProduceCardCategory_ActiveSkill'
                            for h in playable_objs
                            if h.card is not None
                        )
                    except Exception:
                        has_active = True

                chosen_idx = -1
                for idx, (cand_drink, _) in enumerate(drinks_list):
                    if should_use_drink_now(
                        cand_drink,
                        remaining_turns=cur_turns,
                        hp=cur_hp,
                        playable_count=cur_playable,
                        has_active_card=has_active,
                    ):
                        chosen_idx = idx
                        break

                if chosen_idx >= 0:
                    drink_selected_idx = chosen_idx
                    device.click(Rect(xywh=drinks_list[drink_selected_idx][1]))
                    logger.info(
                        'Click drink %s (T=%s, hp=%s)',
                        drinks_list[drink_selected_idx][0].name,
                        cur_turns,
                        cur_hp,
                    )
                    drink_retries += 1
                    if drink_retries > DRINK_MAX_RETRIES:  # 卡死
                        drink_retries = 0
                        drinks_list.pop(drink_selected_idx)
                        drink_selected_idx = -1
                        logger.warning('Drink processing stuck. Force to pop drink.')
                    continue
                else:
                    drink_retries = 0
                    drink_hold_cd.reset().start()
                    logger.debug(
                        'Holding drinks %s for optimal turn window (T=%s, hp=%s).',
                        [d[0].name for d in drinks_list],
                        cur_turns,
                        cur_hp,
                    )

        # 更新卡片数量
        if card_count == -1 or detect_card_count_cd.expired():
            detect_card_count_cd.reset()
            card_count = skill_card_count(img)
            logger.debug("Current card count: %d", card_count)
        # 处理手牌
        if card_count == 0:
            # 处理本回合已无剩余手牌的情况
            # TODO: 使用模板匹配而不是 OCR，提升速度
            no_card_cd.start()
            no_remaining_card = ocr.find(contains("0枚"), rect=R.InProduce.BoxNoSkillCard)
            if no_remaining_card and no_card_cd.expired():
                logger.debug('No remaining card detected. Skip this turn.')
                # TODO: HARD CODEDED
                SKIP_POSITION = Rect(621, 739, 85, 85)
                device.click(SKIP_POSITION)
                no_card_cd.reset()
                continue
        else:
            if try_battle_strategy():
                logger.info("Handle battle strategy success with %d tries", tries)
                sleep(1)
                skip()
                sleep(3.5)
                tries = 0
                timeout_cd.reset()
                drink_hold_cd.stop()
                continue
            if handle_recommended_card(
                card_count=card_count,
                threshold_predicate=threshold_predicate,
                img=img
            ):
                logger.info("Handle recommended card success with %d tries", tries)
                sleep(1)
                skip()
                sleep(3.5)
                tries = 0
                timeout_cd.reset()
                continue
            else:
                tries += 1
        # 检测超时（防止一直卡在检测）
        if timeout_cd.expired():
            if card_count == 0:
                logger.warning("Recommend card detection timeout but no card found.")
                timeout_cd.reset()
                continue
            card_rects = calc_card_position(card_count)
            assert len(card_rects) == card_count, "len(card_rects) != card_count, internal code error!"

            # 让timeout_card_id自增，避免“因为第一张卡无法打出，导致卡在第一张卡上”的情况
            timeout_card_id = timeout_card_id % card_count + 1
            logger.info(f"Recommend card detection timed out. Click {timeout_card_id}-th card.")

            card_rect = card_rects[timeout_card_id - 1]
            device.double_click(Rect(xywh=card_rect[:4]))
            sleep(2)
            timeout_cd.reset()
        # 日期变更检测
        acquisition_date_change_dialog()
        # 结束条件
        if card_count == 0 and end_predicate():
            if not break_cd.started:
                logger.debug('start break_cd')
                break_cd.reset().start()
            if break_cd.expired():
                logger.info("End condition met. do_cards finished.")
                break
        else:
            logger.debug('reset break_cd')
            break_cd.stop()

def do_skips():
    pass

@action("技能卡移动")
def handle_skill_card_move():
    """
    前置条件：技能卡移动对话框\n
    结束状态：对话框结束瞬间
    """
    cards = AnyOf[
        R.InProduce.A,
        R.InProduce.M,
        R.InProduce.T,
    ].find_all()
    if not cards:
        logger.info("No skill cards found")
        return False

    cd = Countdown(sec=3)
    for _ in Loop():
        # 判断对话框是否关闭
        # 已关闭，开始计时
        if not R.InProduce.IconTitleSkillCardMove.exists():
            cd.start()
            if cd.expired():
                logger.info("Skill card move dialog closed.")
                break
        # 没有，要继续选择并确定
        else:
            cd.reset()
            if not cards:
                logger.info("No skill cards left. Retrying...")
                cards = AnyOf[
                    R.InProduce.A,
                    R.InProduce.M,
                    R.InProduce.T,
                ].find_all()
            card = cards.pop()
            device.double_click(card)
            sleep(1)
            dialog.yes()
    logger.debug("Handle skill card move finished.")

@action('获取当前卡牌信息', screenshot_mode='manual')
def obtain_cards(img: MatLike | None = None):
    img = use_screenshot(img)
    cards_rects = AnyOf[
        R.InProduce.A,
        R.InProduce.M,
        R.InProduce.T,
    ].find_all()
    logger.info("Current cards: %s", len(cards_rects))
    cards = []
    for result in cards_rects:
        available = color.find('#7a7d7d', rect=result.rect) is None
        cards.append(SkillCard(available=available, rect=result.rect))
    return cards


def handle_recommended_card(
        card_count: int, timeout: float = 7,
        threshold_predicate: Callable[[int, CardDetectResult], bool] = lambda _, __: True,
        *,
        img: MatLike | None = None,
    ):
    result = detect_recommended_card(card_count, threshold_predicate, img=img, timeout=timeout)
    if result is not None:
        device.double_click(result)
        return result
    return None


@action('获取当前卡片数量', screenshot_mode='manual')
def skill_card_count(img: MatLike | None = None):
    """获取当前持有的技能卡数量"""
    img = use_screenshot(img)
    x, y, w, h = R.InProduce.BoxCardLetter.xywh
    img = img[y:y+h, x:x+w]
    count = image.raw().count(img, R.InProduce.A.template)
    count += image.raw().count(img, R.InProduce.M.template)
    count += image.raw().count(img, R.InProduce.T.template)
    logger.info("Current skill card count: %d", count)
    return count


def detect_recommended_card(
        card_count: int,
        threshold_predicate: Callable[[int, CardDetectResult], bool],
        *,
        img: MatLike | None = None,
        timeout: float = 0,
        interval: float = 1 / 30,
    ):
    from kaa.tasks.produce.new.play_cards.bandai_strategy import (
        detect_recommended_card as _detect_recommended_card,
    )

    if img is not None:
        result = _detect_recommended_card(card_count, threshold_predicate, img=img)
        if result is not None:
            return result

    if timeout <= 0:
        return None

    cd = Countdown(sec=timeout).start()
    for _ in Loop(interval=interval):
        if cd.expired():
            break
        frame = device.screenshot()
        result = _detect_recommended_card(card_count, threshold_predicate, img=frame)
        if result is not None:
            return result
    return None

if __name__ == '__main__':
    img = cv2.imread(r'/resources/jp/in_purodyuusu/produce_exam_1.png')
    print(skill_card_count(img))
