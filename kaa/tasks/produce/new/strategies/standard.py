"""标准培育策略实现。

:class:`StandardStrategy` 是开箱即用的默认培育策略，实现了
:class:`~kaa.tasks.produce.new.strategies.base.ProduceStrategy` 定义的全部钩子，
覆盖授業、外出、考试、行动选择等常规场景的决策逻辑。
"""

from typing import TYPE_CHECKING, Literal
from typing_extensions import override

from kaa.tasks.produce.new.page import SkillCardChangeContext
from kotonebot import logging, sleep, device, Loop
from kotonebot.core import AnyOf
from kotonebot.errors import UnrecoverableError

from kaa.tasks.produce.shared.produce_end import produce_end
from kaa.tasks.produce.new.play_cards.bandai_strategy import BandaiStrategy
from kaa.tasks import R
from kaa.tasks.common import skip
from kaa.tasks.produce.shared.cards import CardDetectResult, do_cards
from kaa.tasks.produce.new.play_cards.expert_strategy import ExpertSystemStrategy, evaluate_card_for_draft
from kaa.tasks.produce.new.play_cards.rl_strategy import OnnxRLStrategy
from kaa.db.auto_eval import get_idol_pitem_triggers
from kaa.kaa_context import produce_solution
from kaa.config.const import ProduceAction
from kaa.tasks.produce.shared.common import ProduceInterrupt, acquisition_date_change_dialog, use_strict_card_detection

from .base import ProduceStrategy

if TYPE_CHECKING:
    from ..page import (
        DrinkSelectContext, ActionSelectContext,
        PracticeContext, ExamContext, CardSelectContext, PItemSelectContext,
        StudyContext, OutingContext, ConsultContext, AllowanceContext,
        SkillCardEnhanceContext, SkillCardRemovalContext,
        PDrinkMaxContext, PDrinkMaxConfirmContext, DateChangeContext,
    )
    from ..controller import ProduceController

logger = logging.getLogger(__name__)

def _lesson_to_sp(lesson: ProduceAction | None) -> ProduceAction | None:
    match lesson:
        case ProduceAction.VISUAL:
            return ProduceAction.VISUAL_SP
        case ProduceAction.VOCAL:
            return ProduceAction.VOCAL_SP
        case ProduceAction.DANCE:
            return ProduceAction.DANCE_SP
        case _:
            return None


Family = Literal['vocal', 'dance', 'visual']
Activity = Literal['lesson', 'study', 'other']


def _family_of(action: ProduceAction) -> Family | None:
    """
    从行动反推这个行动属于哪个三维变种。如果不属于任何变种，返回 None。
    """
    match action:
        case ProduceAction.VOCAL | ProduceAction.VOCAL_SP | ProduceAction.STUDY_VOCAL_HIF:
            return 'vocal'
        case ProduceAction.DANCE | ProduceAction.DANCE_SP | ProduceAction.STUDY_DANCE_HIF:
            return 'dance'
        case ProduceAction.VISUAL | ProduceAction.VISUAL_SP | ProduceAction.STUDY_VISUAL_HIF:
            return 'visual'
        case _:
            return None


def _activity_of(action: ProduceAction) -> Activity:
    """从行动反推活动类型。"""
    if action in (
        ProduceAction.VOCAL, ProduceAction.DANCE, ProduceAction.VISUAL,
        ProduceAction.VOCAL_SP, ProduceAction.DANCE_SP, ProduceAction.VISUAL_SP,
    ):
        return 'lesson'
    if action in (
        ProduceAction.STUDY,
        ProduceAction.STUDY_VISUAL_HIF, ProduceAction.STUDY_VOCAL_HIF, ProduceAction.STUDY_DANCE_HIF,
    ):
        return 'study'
    return 'other'


def _matches(cfg: ProduceAction, avail: ProduceAction) -> bool:
    """匹配行动
    
    这个函数会自动处理变种情况。例如
    1. 如果要匹配的是 LESSON_VO，现在只有 LESSON_VO_SP，那么也会命中。
    2. 匹配 STUDY，现在只有 STUDY_VO，也会命中。
    """
    if cfg == avail:
        return True
    # 单个 STUDY 配置项匹配 HIF 三个细分
    if cfg == ProduceAction.STUDY and _activity_of(avail) == 'study':
        return True
    # 普通课程匹配同 family 的 SP（VOCAL 匹配 VOCAL_SP，以此类推）
    if _activity_of(cfg) == 'lesson' and _activity_of(avail) == 'lesson':
        fam_cfg = _family_of(cfg)
        if fam_cfg is not None and fam_cfg == _family_of(avail):
            return True
    return False


def _build_battle_strategy(threshold_predicate, *, is_exam: bool = True):
    battle_strategy = produce_solution().data.battle_strategy
    logger.info('Battle strategy: %s (is_exam=%s).', battle_strategy, is_exam)
    if battle_strategy == 'bandai':
        return BandaiStrategy(threshold_predicate)
    if battle_strategy == 'expert':
        return ExpertSystemStrategy(is_exam=is_exam)
    if battle_strategy == 'rl':
        return OnnxRLStrategy(is_exam=is_exam)
    raise UnrecoverableError(f'Unknown produce battle strategy: {battle_strategy}')

class StandardStrategy(ProduceStrategy):
    def __init__(self, controller: 'ProduceController') -> None:
        super().__init__(controller)

    def on_study(self, ctx: 'StudyContext'):
        if ctx.is_self_study():
            logger.info("授業 type: Self study.")
            lesson = produce_solution().data.self_study_lesson
            ctx.commit_self_study(lesson)
            logger.info(f"Committed {lesson}.")
        else:
            logger.info("授業 type: Normal.")
            options = ctx.fetch_options()
            # 选中 +30 的选项
            target_btn = next((btn for btn in options if '+30' in btn.description), None)
            if target_btn is None:
                logger.error("Failed to find +30 option. Pick the second button instead.")
                target_btn = options[1]
            logger.debug('Picking "%s".', target_btn.description)
            ctx.commit(options.index(target_btn))

    def on_outing(self, ctx: 'OutingContext'):
        # 固定选中第二个选项
        # TODO: 可能需要二次处理外出事件
        options = ctx.fetch_options()
        target_index = min(1, len(options) - 1)
        ctx.commit(target_index)

    def on_consult(self, ctx: 'ConsultContext'):
        ctx.commit()

    def on_allowance(self, ctx: 'AllowanceContext'):
        ctx.claim()

    def on_pdrink_max(self, ctx: 'PDrinkMaxContext'):
        """处理 P饮料到达上限弹窗"""
        ProduceInterrupt._check_pdrink_max(device.screenshot())

    def on_pdrink_max_confirm(self, ctx: 'PDrinkMaxConfirmContext'):
        """处理 P饮料到达上限确认弹窗"""
        ProduceInterrupt._check_pdrink_max_confirm(device.screenshot())

    def on_date_change(self, ctx: 'DateChangeContext'):
        """处理日期变更弹窗（确认后自动回到培育内）"""
        result = acquisition_date_change_dialog()
        if result is None:
            logger.warning("DATE_CHANGE scene detected but acquisition_date_change_dialog returned None.")

    def on_select_drink(self, ctx: 'DrinkSelectContext'):
        """选择饮料"""
        data = ctx.fetch_select_drink()
        if data.can_skip:
            ctx.commit(data, None)
        else:
            # 默认选择第一个饮料
            ctx.commit(data, data.drinks[0])

    def on_select_card(self, ctx: 'CardSelectContext'):
        """选择技能卡（优先偶像 P-item 触发卡 -> 流派卡组优先级 -> V2 价值评估兜底 -> 推荐卡）。"""
        from kaa.kaa_context import produce_session
        session = produce_session()
        cards = ctx.fetch_cards()
        if session is not None and cards:
            skin_id = session.idol_card or ''
            pitem_card_ids: set[str] = set()
            for spec in get_idol_pitem_triggers(skin_id):
                pitem_card_ids.update(spec.target_card_ids)

            deck = session.deck
            archetype = session.archetype

            def _draft_key(opt):
                if opt.card is None:
                    return (9999, 0.0)
                is_pitem = opt.card._id in pitem_card_ids
                if is_pitem:
                    base_tier = -1
                elif deck is not None:
                    base_tier = deck.query_priority(opt.card)
                else:
                    base_tier = 999
                # Break ties within the same tier (and rank unlisted 2026-2027 cards) with V2 draft value
                base_val = evaluate_card_for_draft(opt.card, archetype=archetype, skin_id=skin_id)
                adj_tier, adj_val = session.adjust_draft_priority(
                    opt.card,
                    base_tier=base_tier,
                    base_score=base_val,
                    is_pitem_trigger=is_pitem,
                )
                return (adj_tier, -adj_val)

            ranked = sorted(cards, key=_draft_key)
            best = ranked[0]
            best_tier, neg_val = _draft_key(best)
            # 只要至少识别出 1 张卡，永远严格采用我们的单流派排序结果（即使 3 张全是差牌也选最不伤卡组的那张，
            # 绝不退回到万代内置推荐导致误拿元气弹/叠盾混轴牌！）
            if best.card is not None:
                logger.info(
                    'Selecting card %s (%s, adj_tier=%d, adj_score=%.1f, owned=%d).',
                    best.card._id,
                    best.card.name,
                    best_tier,
                    -neg_val,
                    session.drafted_card_counts.get(best.card._id, 0),
                )
                session.record_acquired_card(best.card)
                ctx.commit(best)
                return

        recommend = ctx.fetch_recommend_card()
        if recommend:
            id = recommend.card._id if recommend.card else 'unknown'
            name = recommend.card.name if recommend.card else 'unknown'
            logger.info('Selecting recommended card %s (%s).', id, name)
            if session is not None and recommend.card is not None:
                session.record_acquired_card(recommend.card)
            ctx.commit(recommend)
        else:
            if cards:
                card = cards[0]
                id = card.card._id if card.card else 'unknown'
                name = card.card.name if card.card else 'unknown'
                logger.info('Selecting card #1 %s (%s) by default.', id, name)
                if session is not None and card.card is not None:
                    session.record_acquired_card(card.card)
                ctx.commit(card)
            else:
                logger.warning('No cards available to select.')

    def on_select_pitem(self, ctx: 'PItemSelectContext'):
        """选择P道具"""
        ctx.commit(0)

    def on_skill_card_enhance(self, ctx: 'SkillCardEnhanceContext'):
        """技能卡自选强化"""
        ctx.commit(0)

    def on_skill_card_removal(self, ctx: 'SkillCardRemovalContext'):
        """技能卡自选删除"""
        ctx.commit(0)

    @override
    def on_skill_card_change(self, ctx: 'SkillCardChangeContext'):
        if ctx.stage == 1:
            ctx.commit_stage1(0)
        ctx.commit_stage2(0)

    def on_action_select(self, ctx: 'ActionSelectContext'):
        # 行动选择页在切页动画期间可能出现按钮尚未渲染完成的瞬时状态，
        # 此时 fetch_available_actions() 会返回空列表。为避免误判为不可恢复错误
        # 直接中断整个培育任务，无可用行动时等待 1s 后重试（最多 5 次）；
        # 连续多次仍无可用行动才真正抛出异常。
        for attempt in range(5):
            try:
                recommend = ctx.fetch_sensei_tip()
                availables = ctx.fetch_available_actions()[0]
            except Exception:
                logger.error(
                    "Action recognition hit transient state. Skipping and returning... (%d/5)",
                    attempt + 1,
                    exc_info=True,
                )
                skip()
                skip()
                sleep(1)
                return

            # 首先处理优先 SP
            # 如果优先 SP，
            if produce_solution().data.prefer_lesson_ap and ctx.has_sp_lesson():
                # 1. 推荐行动是休息，则休息
                if recommend == ProduceAction.REST:
                    ctx.commit(ProduceAction.REST)
                    return
                
                # 2. 推荐行动是 SP 课程，则执行推荐行动
                sp = _lesson_to_sp(recommend)
                if sp and sp in availables:
                    ctx.commit(sp)
                    return

                # 3. 推荐行动是其他，优先选择 current/max < 0.8 的 SP 课程
                metrics = ctx.fetch_perf_metrics()
                for m in metrics:
                    sp_lesson = _lesson_to_sp(m.lesson)
                    if m.current > 0 and m.max > 0:
                        if m.current / m.max < 0.8 and sp_lesson in availables:
                            ctx.commit(sp_lesson)
                            return
                    else:
                        logger.error('Failed to recognize metrics numbers.', exc_info=True)

                # 4. 如果都 > 0.8，则选择 current 最小的课程
                min_metric = min(metrics, key=lambda x: x.current)
                for available in availables:
                    if _matches(min_metric.lesson, available):
                        ctx.commit(available)
                        return

            # 如果有推荐行动，优先推荐
            if recommend:
                for available in availables:
                    if _matches(recommend, available):
                        ctx.commit(available)
                        return

            # 否则按照配置里的顺序来
            configured_actions = produce_solution().data.actions_order
            for ac in configured_actions:
                if ac == ProduceAction.RECOMMENDED:
                    continue
                for available in availables:
                    if _matches(ac, available):
                        ctx.commit(available)
                        return

            # 无可用行动：等待 1s 后重试（覆盖切页动画等瞬时状态）
            if attempt < 4:
                logger.warning(
                    "No available actions to execute. Waiting 1s and retrying... (%d/5)",
                    attempt + 1,
                )
                sleep(1)
                device.screenshot()
                continue
            break

        raise UnrecoverableError("No available actions to execute.")

    def on_practice_entered(self, ctx: 'PracticeContext'):
        logger.info("Practice started")
        # TODO: 目前练习和考试的实现都不符合数据解析/模拟输入、决策分析这两者分离的写法，后续需要重构
        def threshold_predicate(card_count: int, result: CardDetectResult):
            border_scores = (result.left_score, result.right_score, result.top_score, result.bottom_score)
            is_strict_mode = use_strict_card_detection()
            if is_strict_mode:
                return (
                    result.score >= 0.043
                    and len(list(filter(lambda x: x >= 0.04, border_scores))) >= 3
                )
            else:
                return result.score >= 0.03
            # is_strict_mode 见下方 exam() 中解释
            # 严格模式下区别：
            # 提高平均阈值，且同时要求至少有 3 边达到阈值。

        def end_predicate():
            return not AnyOf[
                R.InProduce.TextClearUntil,
                R.InProduce.TextPerfectUntil
            ].exists()
    
        do_cards(False, threshold_predicate, end_predicate, battle_strategy=_build_battle_strategy(threshold_predicate, is_exam=False))

    def on_practice_exited(self):
        pass

    def on_exam_entered(self, ctx: 'ExamContext'):
        type: Literal['mid', 'final'] = 'final'
        if ctx.is_final_exam():
            type = 'final'
        else:
            type = 'mid'
        logger.info(f"Exam type detected: {type}.")

        def threshold_predicate(card_count: int, result: CardDetectResult):
            is_strict_mode = use_strict_card_detection()
            total = lambda t: result.score >= t  # noqa: E731
            def borders(t):
                # 卡片数量小于三时无遮挡，以及最后一张卡片也总是无遮挡
                if card_count <= 3 or (result.type == card_count - 1):
                    return (
                        result.left_score >= t
                        and result.right_score >= t
                        and result.top_score >= t
                        and result.bottom_score >= t
                    )
                # 其他情况下，卡片的右侧会被挡住，并不会发光
                else:
                    return (
                        result.left_score >= t
                        and result.top_score >= t
                        and result.bottom_score >= t
                    )

            if is_strict_mode:
                if type == 'final':
                    return total(0.4) and borders(0.2)
                else:
                    return total(0.10) and borders(0.01)
            else:
                if type == 'final':
                    if result.type == 10: # SKIP
                        return total(0.4) and borders(0.02)
                    else:
                        return total(0.15) and borders(0.02)
                else:
                    return total(0.10) and borders(0.01)

            # 关于上面阈值的解释：
            # 所有阈值均指卡片周围的“黄色度”，
            # score 指卡片四边的平均黄色度阈值，
            # left_score、right_score、top_score、bottom_score 指卡片每边的黄色度阈值

            # 为什么期中和期末考试阈值不一样：
            # 期末考试的场景为黄昏，背景中含有大量黄色，
            # 非常容易对推荐卡的检测造成干扰。
            # 解决方法是提高平均阈值的同时，为每一边都设置阈值。
            # 这样可以筛选出只有四边都包含黄色的发光卡片，
            # 而由夕阳背景造成的假发光卡片通常不会四边都包含黄色。

            # 为什么需要严格模式：
            # 严格模式主要用于琴音。琴音的服饰上有大量黄色元素，
            # 很容易干扰检测，因此需要针对琴音专门调整阈值。
            # 主要变化是给每一边都设置了阈值。

        from kotonebot import ocr, contains
        def end_predicate():
            return bool(
                not ocr.find(contains('残りターン'), rect=R.InProduce.BoxExamTop)
                and R.Common.ButtonNext.find()
            )

        do_cards(True, threshold_predicate, end_predicate, battle_strategy=_build_battle_strategy(threshold_predicate, is_exam=True))


        R.Common.ButtonNext.wait().click()

        is_exam_passed = True

        # 如果考试失败
        sleep(1) # 避免在动画未播放完毕时点击
        if btn := R.InProduce.TextRechallengeEndProduce.try_wait(timeout=3):
            logger.info('Exam failed, end produce.')
            device.click(btn)
            is_exam_passed = False

        if type == 'final':
            for _ in Loop():
                if ocr.wait_for(contains("メモリー"), timeout=7):
                    device.click_center()
                else:
                    break
            
            produce_end(has_live=is_exam_passed)
            self.controller.abort()
        else:
            if not is_exam_passed:
                produce_end(has_live=False)
                self.controller.abort()