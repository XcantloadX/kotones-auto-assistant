"""HIF 正常打牌培育策略实现。

相比 :class:`~kaa.tasks.produce.new.strategies.hif_grind.HifGrindStrategy` 的“正赛弃赛速刷”，
:class:`HifPlayStrategy` 在 HIF 选拔赛/正赛中正常选择课程/授業并使用配置的打牌策略
（`bandai` / `expert`）完成各轮演出，以获取高评价、活动 Pt 与福引券。
"""

from typing import TYPE_CHECKING
from typing_extensions import override

from kotonebot import logging, sleep, device, Loop, ocr, contains
from kotonebot.errors import UnrecoverableError

from kaa.tasks import R
from kaa.tasks.common import skip
from kaa.config.const import ProduceAction
from kaa.kaa_context import produce_solution
from kaa.tasks.produce.shared.cards import CardDetectResult, do_cards
from kaa.tasks.produce.shared.common import use_strict_card_detection
from kaa.tasks.produce.new.play_cards.expert_strategy import ExpertSystemStrategy

from .base import HifProduceStrategy
from .standard import StandardStrategy, _build_battle_strategy, _matches

if TYPE_CHECKING:
    from ..page import (
        ActionSelectContext,
        ExamContext,
        HifRoundIntervalContext,
        StudyContext,
    )
    from ..controller import ProduceController

logger = logging.getLogger(__name__)


class HifPlayStrategy(StandardStrategy, HifProduceStrategy):
    """HIF 剧本正常打牌策略（兼容选拔赛与正赛）。"""

    def __init__(self, controller: 'ProduceController') -> None:
        super().__init__(controller)

    @override
    def on_study(self, ctx: 'StudyContext'):
        if ctx.is_self_study():
            super().on_study(ctx)
            return
        logger.info('HIF 授業 type: Normal.')
        options = ctx.fetch_options()
        if not options:
            logger.warning('No study options detected in HIF study scene.')
            return
        target_btn = next((btn for btn in options if '+30' in btn.description), None)
        if target_btn is None:
            target_idx = min(1, len(options) - 1)
            ctx.commit(target_idx)
        else:
            ctx.commit(options.index(target_btn))

    @override
    def on_action_select(self, ctx: 'ActionSelectContext'):
        for attempt in range(5):
            try:
                recommend = ctx.fetch_sensei_tip()
                availables = ctx.fetch_available_actions()[0]
            except Exception:
                logger.error(
                    'HIF action recognition hit transient state. Skipping and returning... (%d/5)',
                    attempt + 1,
                    exc_info=True,
                )
                skip()
                skip()
                sleep(1)
                return

            # 1. 优先 SP 课程（除非老师明确推荐休息）
            if produce_solution().data.prefer_lesson_ap and ctx.has_sp_lesson():
                if recommend == ProduceAction.REST and ProduceAction.REST in availables:
                    ctx.commit(ProduceAction.REST)
                    return
                for sp in (ProduceAction.VISUAL_SP, ProduceAction.VOCAL_SP, ProduceAction.DANCE_SP):
                    if sp in availables:
                        ctx.commit(sp)
                        return

            # 2. 跟随老师推荐行动
            if recommend:
                for available in availables:
                    if _matches(recommend, available):
                        ctx.commit(available)
                        return

            # 3. 按配置的行动优先级执行
            configured_actions = list(produce_solution().data.actions_order)
            # 补充 HIF 专属兜底顺序（避免默认配置缺少 GIFT / STUDY_*_HIF）
            fallback_hif_orders = [
                ProduceAction.VISUAL_SP,
                ProduceAction.VOCAL_SP,
                ProduceAction.DANCE_SP,
                ProduceAction.VISUAL,
                ProduceAction.VOCAL,
                ProduceAction.DANCE,
                ProduceAction.STUDY_VISUAL_HIF,
                ProduceAction.STUDY_VOCAL_HIF,
                ProduceAction.STUDY_DANCE_HIF,
                ProduceAction.GIFT,
                ProduceAction.OUTING,
                ProduceAction.CONSULT,
                ProduceAction.REST,
            ]
            for ac in configured_actions + fallback_hif_orders:
                if ac == ProduceAction.RECOMMENDED:
                    continue
                for available in availables:
                    if _matches(ac, available):
                        ctx.commit(available)
                        return

            if attempt < 4:
                logger.warning(
                    'No available actions to execute (HIF play). Waiting 1s and retrying... (%d/5)',
                    attempt + 1,
                )
                sleep(1)
                device.screenshot()
                continue
            break

        raise UnrecoverableError('No available actions to execute (HIF play).')

    @override
    def on_hif_round_interval(self, ctx: 'HifRoundIntervalContext'):
        """HIF 两轮 Round 之间的中场休息：直接结束进入下一轮。"""
        ctx.end()

    @override
    def on_exam_entered(self, ctx: 'ExamContext'):
        logger.info('HIF exam entered (normal play mode).')

        def threshold_predicate(card_count: int, result: CardDetectResult):
            is_strict_mode = use_strict_card_detection()
            total = lambda t: result.score >= t  # noqa: E731

            def borders(t):
                if card_count <= 3 or (result.type == card_count - 1):
                    return (
                        result.left_score >= t
                        and result.right_score >= t
                        and result.top_score >= t
                        and result.bottom_score >= t
                    )
                return (
                    result.left_score >= t
                    and result.top_score >= t
                    and result.bottom_score >= t
                )

            if is_strict_mode:
                return total(0.15) and borders(0.02)
            if result.type == 10:  # SKIP
                return total(0.4) and borders(0.02)
            return total(0.12) and borders(0.015)

        def end_predicate():
            return bool(
                not ocr.find(contains('残りターン'), rect=R.InProduce.BoxExamTop)
                and R.Common.ButtonNext.find()
            )

        # HIF 剧本（选拔赛/正赛）游戏内无万代黄框推荐卡提示，强制使用 V2 ExpertSystemStrategy 打牌
        do_cards(
            True,
            threshold_predicate,
            end_predicate,
            battle_strategy=ExpertSystemStrategy(is_exam=True),
        )

        # 推进至中场休息或结算页面（由 ProduceController 接管后续 HIF_ROUND_INTERVAL / PRODUCE_END）
        for _ in Loop():
            if R.Common.ButtonNext.try_click():
                logger.info('HIF exam next button clicked.')
                sleep(2)
            elif R.InProduce.TextRechallengeEndProduce.try_click():
                logger.info('HIF exam failed, end produce clicked.')
                sleep(2)
            else:
                break
