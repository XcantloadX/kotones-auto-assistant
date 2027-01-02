"""HIF 正常打牌培育策略实现。

相比 :class:`~kaa.tasks.produce.new.strategies.hif_grind.HifGrindStrategy` 的“正赛弃赛速刷”，
:class:`HifPlayStrategy` 在 HIF 选拔赛/正赛中正常选择课程/授業并使用配置的打牌策略
（`bandai` / `expert`）完成各轮演出，以获取高评价、活动 Pt 与福引券。
"""

import re
from typing import TYPE_CHECKING, Literal
from typing_extensions import override

from kotonebot import logging, sleep, device, Loop, ocr, contains
from kotonebot.errors import UnrecoverableError
from kotonebot.primitives import Rect

from kaa.tasks import R
from kaa.tasks.common import skip
from kaa.config.const import ProduceAction
from kaa.db.auto_eval import get_idol_stat_priority
from kaa.kaa_context import produce_session, produce_solution
from kaa.tasks.produce.shared.cards import CardDetectResult, do_cards
from kaa.tasks.produce.shared.common import use_strict_card_detection
from kaa.tasks.produce.new.play_cards.expert_strategy import ExpertSystemStrategy
from kaa.tasks.produce.new.play_cards.rl_strategy import OnnxRLStrategy

from .base import HifProduceStrategy
from .standard import StandardStrategy, _build_battle_strategy, _lesson_to_sp, _matches

StatKey = Literal['vocal', 'dance', 'visual']

# Action-select screen live stat bonus percentage pill boxes (720x1280 logical space)
_BONUS_PCT_BOXES: dict[StatKey, Rect] = {
    'vocal': Rect(165, 745, 110, 38),
    'dance': Rect(305, 745, 110, 38),
    'visual': Rect(445, 745, 110, 38),
}

_STAT_TO_SP: dict[StatKey, ProduceAction] = {
    'vocal': ProduceAction.VOCAL_SP,
    'dance': ProduceAction.DANCE_SP,
    'visual': ProduceAction.VISUAL_SP,
}

_STAT_TO_LESSON: dict[StatKey, ProduceAction] = {
    'vocal': ProduceAction.VOCAL,
    'dance': ProduceAction.DANCE,
    'visual': ProduceAction.VISUAL,
}

_STAT_TO_STUDY_HIF: dict[StatKey, ProduceAction] = {
    'vocal': ProduceAction.STUDY_VOCAL_HIF,
    'dance': ProduceAction.STUDY_DANCE_HIF,
    'visual': ProduceAction.STUDY_VISUAL_HIF,
}


def _read_live_stat_bonus_order() -> tuple[StatKey, StatKey, StatKey] | None:
    """Read live Vo/Da/Vi bonus percentages (e.g. 10.0% / 39.4% / 29.4%) on ACTION_SELECT."""
    parsed: dict[StatKey, float] = {}
    for stat, box in _BONUS_PCT_BOXES.items():
        try:
            texts = ocr.ocr(rect=box, lang='en', only_rec=True)
            joined = ' '.join(t.text for t in texts).replace(':', '.')
            m = re.search(r'(\d+(?:\.\d+)?)\s*%?', joined)
            if m:
                val = float(m.group(1))
                # Guard against OCR dropping decimal point (e.g. 394 instead of 39.4)
                if val > 100.0:
                    val /= 10.0
                parsed[stat] = val
        except Exception:
            continue
    if len(parsed) < 2:
        return None
    ordered = sorted(
        ('vocal', 'dance', 'visual'),
        key=lambda s: parsed.get(s, -1.0),
        reverse=True,
    )
    logger.info('HIF live stat bonus order: %s (parsed=%s)', ordered, parsed)
    return (ordered[0], ordered[1], ordered[2])  # type: ignore[return-value]


# Primary / Secondary stat ratio guard: once primary exceeds secondary by > 1.45x
# (and primary >= 450), promote secondary (e.g. Visual) ahead of primary (e.g. Dance)
# so both main & sub stats stay balanced along Bandai's high-slope exam curve!
_PRIMARY_TO_SECONDARY_MAX_RATIO = 1.45
_PRIMARY_MIN_FOR_RATIO_GUARD = 450
_STAT_SATURATION_FRAC = 0.85


def _balance_stat_order(
    base_order: tuple[StatKey, StatKey, StatKey],
    metrics_by_lesson: dict[ProduceAction, tuple[int, int]],
) -> list[StatKey]:
    """Dynamically reorder Vo/Da/Vi based on live stat ratio and cap saturation."""
    pri, sec, ter = base_order
    cur_pri, max_pri = metrics_by_lesson.get(_STAT_TO_LESSON[pri], (0, 3000))
    cur_sec, max_sec = metrics_by_lesson.get(_STAT_TO_LESSON[sec], (0, 3000))
    cur_ter, max_ter = metrics_by_lesson.get(_STAT_TO_LESSON[ter], (0, 3000))

    pri_sat = max_pri > 0 and (cur_pri / max_pri) >= _STAT_SATURATION_FRAC
    sec_sat = max_sec > 0 and (cur_sec / max_sec) >= _STAT_SATURATION_FRAC
    ter_sat = max_ter > 0 and (cur_ter / max_ter) >= _STAT_SATURATION_FRAC

    order: list[StatKey] = [pri, sec, ter]

    # 1. Ratio guard: if primary/secondary > 1.45x (e.g. Da=1100 vs Vi=650 -> 1.69x)
    #    and secondary isn't near cap, promote secondary ahead of primary!
    if (
        not sec_sat
        and cur_pri >= _PRIMARY_MIN_FOR_RATIO_GUARD
        and cur_pri > max(1, cur_sec) * _PRIMARY_TO_SECONDARY_MAX_RATIO
    ):
        logger.info(
            'HIF stat-ratio guard: %s=%d / %s=%d (ratio=%.2f > %.2f) -> promoting %s!',
            pri,
            cur_pri,
            sec,
            cur_sec,
            cur_pri / max(1, cur_sec),
            _PRIMARY_TO_SECONDARY_MAX_RATIO,
            sec,
        )
        order = [sec, pri, ter]

    # 2. Push saturated (>= 85% of cap) stats behind unsaturated stats
    unsaturated = [
        s for s in order
        if not (
            (s == pri and pri_sat)
            or (s == sec and sec_sat)
            or (s == ter and ter_sat)
        )
    ]
    saturated = [s for s in order if s not in unsaturated]
    return unsaturated + saturated


def _resolve_stat_order() -> tuple[StatKey, StatKey, StatKey]:
    """Order Vo/Da/Vi by live equipped bonus % (falling back to IdolCard growth rates)."""
    live = _read_live_stat_bonus_order()
    if live is not None:
        return live
    sess = produce_session()
    skin_id = sess.idol_card if sess is not None else None
    return get_idol_stat_priority(skin_id)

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

            base_order = _resolve_stat_order()
            metrics_by_lesson: dict[ProduceAction, tuple[int, int]] = {}
            try:
                for m in ctx.fetch_perf_metrics():
                    if m.max > 0:
                        metrics_by_lesson[m.lesson] = (m.current, m.max)
            except Exception:
                pass

            stat_order = _balance_stat_order(base_order, metrics_by_lesson)
            top_stat = stat_order[0]
            primary_stats = set(base_order[:2])

            # 0. 低体力硬保护（优先于 SP 与主副比值切课，彻底避免体力耗尽仍强点课程或卡死）
            if ProduceAction.REST in availables:
                cur_hp, max_hp, bar_ratio = ctx.fetch_stamina()
                low_hp = (
                    (cur_hp is not None and (cur_hp <= 10 or (max_hp is not None and max_hp > 0 and cur_hp / max_hp <= 0.25)))
                    or (cur_hp is None and bar_ratio <= 0.22)
                )
                if low_hp or recommend == ProduceAction.REST:
                    logger.info(
                        'Choosing REST (stamina=%s/%s, bar=%.0f%%, sensei=%s).',
                        cur_hp,
                        max_hp,
                        bar_ratio * 100.0,
                        recommend.name if recommend else None,
                    )
                    ctx.commit(ProduceAction.REST)
                    return

            # 1. 优先 SP 课程（低体力/老师推荐休息已在上方拦截）
            #    按当前实测三维加成% + 主副属性比值平衡（Da/Vi > 1.45 自动切副属性）+ 防溢出排序！
            if produce_solution().data.prefer_lesson_ap and ctx.has_sp_lesson():
                # 1a. 若比值未失衡且老师推荐的是前二主属性出 SP，跟进；若比值已触发切副属性则严格按平衡序选
                ratio_flipped = stat_order[0] != base_order[0]
                rec_sp = _lesson_to_sp(recommend)
                if not ratio_flipped and rec_sp is not None and rec_sp in availables:
                    rec_stat = next((s for s, a in _STAT_TO_SP.items() if a == rec_sp), None)
                    if rec_stat in primary_stats:
                        ctx.commit(rec_sp)
                        return

                # 1b. 按平衡后的属性序选 SP 课
                for stat in stat_order:
                    sp = _STAT_TO_SP[stat]
                    if sp in availables:
                        ctx.commit(sp)
                        return

            # 2. 跟随老师推荐行动（若当前触发主副比值失衡保护且平衡目标课存在，则优先补弱项）
            ratio_flipped = stat_order[0] != base_order[0]
            if ratio_flipped:
                for candidate in (_STAT_TO_SP[top_stat], _STAT_TO_LESSON[top_stat], _STAT_TO_STUDY_HIF[top_stat]):
                    if candidate in availables:
                        ctx.commit(candidate)
                        return

            if recommend:
                for available in availables:
                    if _matches(recommend, available):
                        ctx.commit(available)
                        return

            # 3. 按平衡后的三维动态优先级 + 配置兜底顺序执行
            dynamic_hif_orders = [
                *(_STAT_TO_SP[s] for s in stat_order),
                *(_STAT_TO_LESSON[s] for s in stat_order),
                *(_STAT_TO_STUDY_HIF[s] for s in stat_order),
                ProduceAction.GIFT,
                ProduceAction.OUTING,
                ProduceAction.CONSULT,
                ProduceAction.REST,
            ]
            configured_actions = list(produce_solution().data.actions_order)
            for ac in dynamic_hif_orders + configured_actions:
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

        # HIF 剧本（选拔赛/正赛）游戏内无万代黄框推荐卡提示：
        # 当配置 battle_strategy='rl' 时启用训练好的 ONNX 强化学习策略（含 V2 自动兜底与实机校准日志），
        # 否则使用 V2 ExpertSystemStrategy 打牌。
        strat_name = produce_solution().data.battle_strategy
        strategy = (
            OnnxRLStrategy(is_exam=True)
            if strat_name == 'rl'
            else ExpertSystemStrategy(is_exam=True)
        )
        logger.info('HIF exam battle strategy: %s (%s).', strat_name, type(strategy).__name__)
        do_cards(
            True,
            threshold_predicate,
            end_predicate,
            battle_strategy=strategy,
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
