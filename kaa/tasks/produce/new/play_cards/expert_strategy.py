"""V2 Data-Driven & Stateful Card-Playing Strategy for Gakuen Idolmaster.

Combines:
1. Bandai's official ``ProduceExamAutoEvaluation`` archetype × remaining-turn weights
   and ``ProduceExamAutoPlayProduceCardEvaluation`` per-card turn overrides from ``game.db``.
2. Recursive resolution of ``ProduceExamStatusEnchant``, ``ExamEffectTimer``,
   ``ExamEffectTimerEndTurn``, ``ExamAddGrowEffect``, and ``ExamStatusEnchantEncore``.
3. Dynamic idol unique P-item CardPlay trigger synergy (covers all 54+ idols, e.g.
   ``[Campus mode!!] 藤田ことね`` -> ``思い出し笑い`` granting +1 playable action & 好印象+2).
4. Lightweight intra-battle state tracking (estimated Review / Aggressive / LessonBuff /
   ParameterBuff / Anomaly stance / Enthusiastic / P-item trigger charges / double-cast).
5. Full coverage of all 109 ``ProduceExamEffectType`` enum members (2026-2027 schema),
   including Legend (LR) cards, Switch/Conversion cards, deck compression (``Lost``),
   and accurate Genki vs HP survivability math.
"""

from dataclasses import dataclass, field
from typing import Literal
from typing_extensions import assert_never, override

from kotonebot import logging

from kaa.db.auto_eval import (
    IdolPItemTriggerSpec,
    auto_eval_weight,
    card_turn_override,
    get_card_category,
    get_exam_effect,
    get_idol_pitem_triggers,
    get_status_enchant,
    grow_effect_evaluation,
    resolve_archetype,
    resolve_chained_effect,
)
from kaa.db.constants import ProduceExamEffectType
from kaa.db.skill_card import ProduceExamEffect, SkillCard
from kaa.db._util import parse_id_list
from kaa.kaa_context import produce_session

from .page import LessonBattleContext
from .strategy import AbstractBattleStrategy
from .ui import CardGameObject

logger = logging.getLogger(__name__)

StanceName = Literal['none', 'preservation', 'over_preservation', 'concentration', 'full_power']

_OVERRIDE_BOOST = 22000.0
_OVERRIDE_HOLD_PENALTY = -28000.0
_TROUBLE_CARD_PENALTY = -50000.0


def _default(val: int | None, default: int) -> int:
    return val if val is not None else default


@dataclass
class BattleState:
    """Lightweight stateful battle estimator updated after each committed card."""

    last_remaining_turns: int | None = None
    turn_plays: int = 0
    cards_played_total: int = 0
    est_review: float = 0.0
    est_aggressive: float = 0.0
    est_lesson_buff: float = 0.0
    est_param_buff: float = 0.0
    est_zetsukou: float = 0.0
    est_stance: StanceName = 'none'
    est_full_power_pt: float = 0.0
    est_enthusiastic: float = 0.0
    est_consumed_block: float = 0.0
    double_cast_active: bool = False
    pitem_triggers_used: dict[str, int] = field(default_factory=dict)

    def sync_turn(self, remaining_turns: int) -> None:
        if remaining_turns <= 0 or remaining_turns > 20:
            return
        if self.last_remaining_turns is None:
            self.last_remaining_turns = remaining_turns
            return
        if remaining_turns > self.last_remaining_turns:
            # Remaining turns increased significantly -> new battle started.
            # Allow +1/+2 turn jump from ExamExtraTurn within the same battle.
            if remaining_turns - self.last_remaining_turns >= 3:
                self.reset(remaining_turns)
                return
            self.last_remaining_turns = remaining_turns
            return
        if remaining_turns < self.last_remaining_turns:
            elapsed = self.last_remaining_turns - remaining_turns
            self.last_remaining_turns = remaining_turns
            self.turn_plays = 0
            self.double_cast_active = False
            self.est_enthusiastic = 0.0
            self.est_review = max(0.0, self.est_review - elapsed)
            self.est_param_buff = max(0.0, self.est_param_buff - elapsed)
            self.est_zetsukou = max(0.0, self.est_zetsukou - elapsed)
            if self.est_stance == 'full_power':
                self.est_stance = 'none'

    def reset(self, remaining_turns: int | None = None) -> None:
        self.last_remaining_turns = remaining_turns
        self.turn_plays = 0
        self.cards_played_total = 0
        self.est_review = 0.0
        self.est_aggressive = 0.0
        self.est_lesson_buff = 0.0
        self.est_param_buff = 0.0
        self.est_zetsukou = 0.0
        self.est_stance = 'none'
        self.est_full_power_pt = 0.0
        self.est_enthusiastic = 0.0
        self.est_consumed_block = 0.0
        self.double_cast_active = False
        self.pitem_triggers_used.clear()

    def record_play(
        self,
        card: SkillCard,
        genki: int,
        triggered_pitems: list[IdolPItemTriggerSpec],
    ) -> None:
        self.turn_plays += 1
        self.cards_played_total += 1
        if card.stamina and card.stamina > 0:
            self.est_consumed_block += min(genki, card.stamina)

        # Consuming a pending double-cast buff (unless this card itself sets one)
        sets_double_cast = False
        all_effects: list[ProduceExamEffect] = []
        for pe in card.play_effects:
            if pe.produce_exam_effect is not None:
                all_effects.append(pe.produce_exam_effect)
        for spec in triggered_pitems:
            key = f'{spec.item_id}:{spec.effect_ids}'
            self.pitem_triggers_used[key] = self.pitem_triggers_used.get(key, 0) + 1
            for eid in spec.effect_ids:
                ee = get_exam_effect(eid)
                if ee is not None:
                    all_effects.append(ee)

        for eff in all_effects:
            et = eff.effect_type
            if et is None:
                continue
            v1 = _default(eff.effect_value1, 0)
            turn = _default(eff.effect_turn, 0)
            if et == ProduceExamEffectType.ExamReview:
                self.est_review += v1
            elif et == ProduceExamEffectType.ExamReviewValueMultiple:
                self.est_review *= 1.0 + v1 / 1000.0
            elif et == ProduceExamEffectType.ExamReviewReduce:
                self.est_review = max(0.0, self.est_review - v1)
            elif et == ProduceExamEffectType.ExamCardPlayAggressive:
                self.est_aggressive += v1
            elif et == ProduceExamEffectType.ExamAggressiveReduce:
                self.est_aggressive = max(0.0, self.est_aggressive - v1)
            elif et == ProduceExamEffectType.ExamLessonBuff:
                self.est_lesson_buff += v1
            elif et == ProduceExamEffectType.ExamLessonBuffReduce:
                self.est_lesson_buff = max(0.0, self.est_lesson_buff - v1)
            elif et == ProduceExamEffectType.ExamParameterBuff:
                self.est_param_buff += max(1, turn)
            elif et == ProduceExamEffectType.ExamParameterBuffReduce:
                self.est_param_buff = max(0.0, self.est_param_buff - max(1, v1))
            elif et == ProduceExamEffectType.ExamParameterBuffMultiplePerTurn:
                self.est_zetsukou += max(1, turn)
            elif et == ProduceExamEffectType.ExamConcentration:
                if self.est_stance in ('preservation', 'over_preservation'):
                    # Leaving Preservation into Concentration grants 熱意!
                    self.est_enthusiastic += 8.0 if self.est_stance == 'over_preservation' else 5.0
                self.est_stance = 'concentration'
            elif et == ProduceExamEffectType.ExamPreservation:
                self.est_stance = 'over_preservation' if v1 >= 2 else 'preservation'
            elif et == ProduceExamEffectType.ExamOverPreservation:
                self.est_stance = 'over_preservation'
            elif et == ProduceExamEffectType.ExamFullPower:
                self.est_stance = 'full_power'
            elif et == ProduceExamEffectType.ExamStanceReset:
                self.est_stance = 'none'
            elif et == ProduceExamEffectType.ExamFullPowerPoint:
                self.est_full_power_pt += v1
            elif et == ProduceExamEffectType.ExamEnthusiasticAdditive:
                self.est_enthusiastic += v1
            elif et == ProduceExamEffectType.ExamEnthusiasticMultiple:
                self.est_enthusiastic = max(self.est_enthusiastic, 4.0) * (1.0 + v1 / 1000.0)
            elif et == ProduceExamEffectType.ExamCardSearchEffectPlayCountBuff:
                sets_double_cast = True

        # Deduct extra buff costs (cost_type)
        cval = _default(card.cost_value, 0)
        if cval > 0 and card.cost_type:
            if card.cost_type == 'ExamCostType_ExamReview':
                self.est_review = max(0.0, self.est_review - cval)
            elif card.cost_type == 'ExamCostType_ExamCardPlayAggressive':
                self.est_aggressive = max(0.0, self.est_aggressive - cval)
            elif card.cost_type == 'ExamCostType_ExamLessonBuff':
                self.est_lesson_buff = max(0.0, self.est_lesson_buff - cval)
            elif card.cost_type == 'ExamCostType_ExamParameterBuff':
                self.est_param_buff = max(0.0, self.est_param_buff - cval)
            elif card.cost_type == 'ExamCostType_ExamParameterBuffMultiplePerTurn':
                self.est_zetsukou = max(0.0, self.est_zetsukou - cval)
            elif card.cost_type == 'ExamCostType_ExamFullPowerPoint':
                self.est_full_power_pt = max(0.0, self.est_full_power_pt - cval)

        if sets_double_cast:
            self.double_cast_active = True
        elif self.double_cast_active:
            self.double_cast_active = False


class ExpertSystemStrategy(AbstractBattleStrategy):
    """Bandai-calibrated, stateful, archetype-aware battle card evaluator."""

    def __init__(self, *, is_exam: bool = True) -> None:
        self.is_exam = is_exam
        self.state = BattleState()

    def notify_double_cast_drink(self) -> None:
        """Called when a double-cast drink (e.g. 特製ハツボシエキス) is activated."""
        self.state.double_cast_active = True

    def _active_context_meta(self, card: SkillCard) -> tuple[ProduceExamEffectType, str | None]:
        skin_id: str | None = None
        try:
            sess = produce_session()
            if sess is not None and sess.idol_card:
                skin_id = sess.idol_card
                if sess.archetype is not None:
                    return sess.archetype, skin_id
        except Exception:
            pass
        return resolve_archetype(skin_id, card.plan_type), skin_id

    def _matching_pitem_triggers(
        self,
        card: SkillCard,
        skin_id: str | None,
    ) -> list[IdolPItemTriggerSpec]:
        if not skin_id:
            return []
        triggers = get_idol_pitem_triggers(skin_id)
        matched: list[IdolPItemTriggerSpec] = []
        card_effect_types: set[str] | None = None
        for spec in triggers:
            key = f'{spec.item_id}:{spec.effect_ids}'
            if spec.max_count > 0 and self.state.pitem_triggers_used.get(key, 0) >= spec.max_count:
                continue
            if spec.target_card_ids and card._id not in spec.target_card_ids:
                continue
            if spec.target_categories and (card.category or '') not in spec.target_categories:
                continue
            if spec.target_effect_type:
                if card_effect_types is None:
                    card_effect_types = {
                        pe.produce_exam_effect.effect_type.value
                        for pe in card.play_effects
                        if pe.produce_exam_effect and pe.produce_exam_effect.effect_type
                    }
                if spec.target_effect_type not in card_effect_types:
                    continue
            matched.append(spec)
        return matched

    @override
    def on_action(self, ctx: 'LessonBattleContext') -> bool:
        hands = ctx.fetch_hands()
        if not hands:
            return False
        playable = [h for h in hands if h is not None and h.available and h.card is not None]
        if not playable:
            logger.info('No playable cards available, fallback to recommended card detection.')
            return False

        raw_turns = ctx.fetch_remaining_turns()
        if raw_turns is not None and 1 <= raw_turns <= 20:
            remaining_turns = raw_turns
        else:
            remaining_turns = self.state.last_remaining_turns if self.state.last_remaining_turns is not None else 6
        hp = _default(ctx.fetch_hp(), 20)
        genki = _default(ctx.fetch_stamina(), 0)
        self.state.sync_turn(remaining_turns)

        scored: list[tuple[float, CardGameObject]] = []
        for cgo in playable:
            s = self.evaluate_card(
                cgo.card,  # type: ignore[arg-type]
                remaining_turns=remaining_turns,
                hp=hp,
                genki=genki,
                playable_count=len(playable),
            )
            scored.append((s, cgo))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        best_score, best_card = scored[0]
        logger.info(
            'ExpertV2 selected %s (score=%.1f, T=%d, hp=%d, genki=%d, hand=%s)',
            best_card.card.name if best_card.card else best_card.res_name,
            best_score,
            remaining_turns,
            hp,
            genki,
            [(c.card.name if c.card else '?', round(sc, 1)) for sc, c in scored],
        )

        if best_card.card is not None:
            _, skin_id = self._active_context_meta(best_card.card)
            pitems = self._matching_pitem_triggers(best_card.card, skin_id)
            self.state.record_play(best_card.card, genki, pitems)

        ctx.commit(best_card)
        return True

    def _evaluate_card(self, ctx: 'LessonBattleContext', card: CardGameObject) -> float:
        """Backward-compatible wrapper for agent inspect/step callers."""
        if not card.card:
            logger.warning('Unrecognized card encountered in expert strategy. %s', card)
            return -9999.0
        remaining_turns = _default(ctx.fetch_remaining_turns(), 6)
        hp = _default(ctx.fetch_hp(), 20)
        genki = _default(ctx.fetch_stamina(), 0)
        hands = ctx.fetch_hands() or []
        playable_count = sum(1 for h in hands if h is not None and h.available and h.card is not None)
        return self.evaluate_card(
            card.card,
            remaining_turns=remaining_turns,
            hp=hp,
            genki=genki,
            playable_count=max(1, playable_count),
        )

    def evaluate_card(
        self,
        card: SkillCard,
        *,
        remaining_turns: int,
        hp: int,
        genki: int,
        playable_count: int = 3,
        archetype_override: ProduceExamEffectType | None = None,
        skin_id_override: str | None = None,
        ignore_hold_override: bool = False,
    ) -> float:
        if card.category == 'ProduceCardCategory_Trouble':
            return _TROUBLE_CARD_PENALTY

        archetype, skin_id = self._active_context_meta(card)
        if archetype_override is not None:
            archetype = archetype_override
        if skin_id_override is not None:
            skin_id = skin_id_override

        has_playable_add = any(
            pe.produce_exam_effect is not None
            and pe.produce_exam_effect.effect_type == ProduceExamEffectType.ExamPlayableValueAdd
            for pe in card.play_effects
        )
        matched_pitems = self._matching_pitem_triggers(card, skin_id)
        for spec in matched_pitems:
            for eid in spec.effect_ids:
                ee = get_exam_effect(eid)
                if ee is not None and ee.effect_type == ProduceExamEffectType.ExamPlayableValueAdd:
                    has_playable_add = True

        # 1. Core effect valuation (Bandai weights + recursive enchant/timer/grow)
        score_effects = 0.0
        for pe in card.play_effects:
            eff = pe.produce_exam_effect
            if eff is None or eff.effect_type is None:
                continue
            eff_score = self._score_effect(
                eff,
                archetype=archetype,
                remaining_turns=remaining_turns,
                hp=hp,
                genki=genki,
                playable_count=playable_count,
                has_playable_add=has_playable_add,
                card=card,
                depth=0,
            )
            # Discount conditional PlayEffects (e.g. "if >=2 Trouble cards" or "if LessonBuff >= 10")
            if pe._produce_exam_trigger_id:
                tid = pe._produce_exam_trigger_id.lower()
                if 'trouble' in tid or 'card_search_count' in tid:
                    eff_score *= 0.25
                else:
                    eff_score *= 0.5
            score_effects += eff_score

        # 2. Idol P-item CardPlay synergy bonus (e.g., Campus Kotone -> 思い出し笑い!)
        for spec in matched_pitems:
            for eid in spec.effect_ids:
                ee = get_exam_effect(eid)
                if ee is None or ee.effect_type is None:
                    continue
                score_effects += self._score_effect(
                    ee,
                    archetype=archetype,
                    remaining_turns=remaining_turns,
                    hp=hp,
                    genki=genki,
                    playable_count=playable_count,
                    has_playable_add=has_playable_add,
                    card=card,
                    depth=1,
                )

        # 3. Double-cast buff synergy (if 国民的アイドル or 特製ハツボシエキス is active!)
        if self.state.double_cast_active and score_effects > 0:
            if card.category == 'ProduceCardCategory_ActiveSkill' or not has_playable_add:
                score_effects *= 1.85

        # 4. Bandai official per-card turn override (+1M -> boost, -100k -> hold)
        raw_override = card_turn_override(card._id, remaining_turns)
        score_override = 0.0
        if raw_override >= 100000:
            score_override = _OVERRIDE_BOOST
        elif raw_override <= -50000 and not ignore_hold_override:
            score_override = _OVERRIDE_HOLD_PENALTY

        # 4b. Free-action sequencing bonus: playing a +1-action card FIRST lets us STILL
        # play the best remaining card in hand on the exact same turn (unless double-cast is primed!).
        if (
            has_playable_add
            and playable_count >= 2
            and raw_override >= 0
            and not self.state.double_cast_active
            and score_effects > 0
        ):
            score_override += 18000.0 if remaining_turns >= 2 else 10000.0

        # 5. Deck compression bonus for early/mid one-time-use (Lost) setup cards
        score_meta = 0.0
        if (
            card.play_move_position_type == 'ProduceCardMovePositionType_Lost'
            and remaining_turns >= 4
            and raw_override >= 0
            and score_effects > 500.0
        ):
            score_meta += 2400.0 if card.category == 'ProduceCardCategory_MentalSkill' else 1200.0

        # 6. Mild rarity / signature tie-breaker (never overrides real strategic math)
        card_rarity = card.rarity or ''
        if card_rarity == 'ProduceCardRarity_Legend':
            score_meta += 3500.0
        elif '-ido-' in (card._id or ''):
            score_meta += 1800.0
        elif card_rarity == 'ProduceCardRarity_Ssr':
            score_meta += 800.0
        elif card_rarity == 'ProduceCardRarity_Sr':
            score_meta += 300.0
        elif card.is_initial or card_rarity == 'ProduceCardRarity_N':
            score_meta -= 900.0

        # 7. Accurate Genki vs HP cost & buff cost deduction
        score_cost = self._score_cost(
            card,
            archetype=archetype,
            remaining_turns=remaining_turns,
            hp=hp,
            genki=genki,
        )

        total = score_effects + score_override + score_meta + score_cost
        logger.debug(
            'Eval %s (T=%d, %s): effects=%.1f override=%.1f meta=%.1f cost=%.1f total=%.1f',
            card.name,
            remaining_turns,
            archetype.name,
            score_effects,
            score_override,
            score_meta,
            score_cost,
            total,
        )
        return total

    def _w(self, archetype: ProduceExamEffectType, remaining_turns: int, eval_type: str) -> float:
        ev, _ = auto_eval_weight(archetype, remaining_turns, eval_type)
        return float(ev)

    def _param_multiplier(self) -> float:
        mult = 1.0
        if self.state.est_zetsukou > 0 and self.state.est_param_buff > 0:
            mult *= 1.5 + 0.1 * min(self.state.est_param_buff, 15.0)
        elif self.state.est_param_buff > 0:
            mult *= 1.5
        if self.state.est_stance == 'full_power':
            mult *= 3.0
        elif self.state.est_stance == 'concentration':
            mult *= 2.0
        elif self.state.est_stance == 'preservation':
            mult *= 0.5
        elif self.state.est_stance == 'over_preservation':
            mult *= 0.25
        return mult

    def _score_cost(
        self,
        card: SkillCard,
        *,
        archetype: ProduceExamEffectType,
        remaining_turns: int,
        hp: int,
        genki: int,
    ) -> float:
        penalty = 0.0
        w_stamina = max(self._w(archetype, remaining_turns, 'Stamina'), 120.0 if not self.is_exam else 60.0)
        w_block = self._w(archetype, remaining_turns, 'Block')

        green_cost = _default(card.stamina, 0)
        red_cost = _default(card.force_stamina, 0)
        if green_cost > 0:
            genki_spent = min(genki, green_cost)
            hp_spent = max(0, green_cost - genki)
        elif red_cost > 0:
            genki_spent = 0
            hp_spent = red_cost
        else:
            genki_spent = 0
            hp_spent = 0

        if hp_spent > 0:
            # In Lessons HP carries into future weeks; in Exams only low HP hurts.
            hp_factor = 1.2 if not self.is_exam else (0.15 if remaining_turns <= 1 else 0.75)
            penalty -= hp_spent * w_stamina * hp_factor
            hp_after = hp - hp_spent
            if hp_after <= 2 and remaining_turns > 1:
                penalty -= 6000.0
            elif hp_after <= 5 and not self.is_exam:
                penalty -= 2500.0
        if genki_spent > 0 and remaining_turns > 1:
            penalty -= genki_spent * w_block * 0.2

        # Extra resource costs (Review / Aggressive / LessonBuff / ParameterBuff / FullPowerPoint)
        cval = _default(card.cost_value, 0)
        if cval > 0 and card.cost_type and card.cost_type != 'ExamCostType_Unknown':
            cost_map = {
                'ExamCostType_ExamReview': 'ExamReview',
                'ExamCostType_ExamCardPlayAggressive': 'ExamCardPlayAggressive',
                'ExamCostType_ExamLessonBuff': 'ExamLessonBuff',
                'ExamCostType_ExamParameterBuff': 'ExamParameterBuff',
                'ExamCostType_ExamParameterBuffMultiplePerTurn': 'ParameterBuffMultiplePerTurn',
                'ExamCostType_ExamFullPowerPoint': 'ExamFullPowerPointTotal',
            }
            ev_name = cost_map.get(card.cost_type)
            if ev_name:
                # Discount cost on late turns when cashing in buffs for finisher bursts
                cashin_discount = 0.25 if remaining_turns <= 3 else 0.55
                penalty -= cval * self._w(archetype, remaining_turns, ev_name) * cashin_discount

        return penalty

    def _score_effect(
        self,
        eff: ProduceExamEffect,
        *,
        archetype: ProduceExamEffectType,
        remaining_turns: int,
        hp: int,
        genki: int,
        playable_count: int,
        has_playable_add: bool,
        card: SkillCard,
        depth: int,
    ) -> float:
        et = eff.effect_type
        if et is None:
            return 0.0

        v1 = _default(eff.effect_value1, 0)
        v2 = _default(eff.effect_value2, 0)
        cnt = max(1, _default(eff.effect_count, 1))
        turn = _default(eff.effect_turn, 0)
        eff_turns = remaining_turns if turn < 0 else min(max(1, turn), remaining_turns)
        late = remaining_turns <= 3
        w_param = max(self._w(archetype, remaining_turns, 'Parameter'), 80.0)
        pmult = self._param_multiplier()

        match et:
            # ── Direct & Scaling Parameter Attacks ──────────────────────────
            case ProduceExamEffectType.ExamLesson:
                base = v1 + self.state.est_lesson_buff + self.state.est_enthusiastic
                return base * cnt * pmult * w_param

            case ProduceExamEffectType.ExamLessonFix:
                return v1 * cnt * w_param

            case ProduceExamEffectType.ExamMultipleLessonBuffLesson:
                buff_scale = 1.0 + (v2 / 1000.0 if v2 > 0 else 1.0)
                est_lb = max(self.state.est_lesson_buff, 10.0 if late else 3.0)
                return (v1 + est_lb * buff_scale) * cnt * pmult * w_param

            case ProduceExamEffectType.ExamLessonAddMultipleParameterBuff:
                extra_mult = 1.0 + (0.5 * (1.0 + v2 / 1000.0) if (self.state.est_param_buff > 0 or late) else 0.0)
                return (v1 + self.state.est_lesson_buff) * cnt * extra_mult * w_param

            case ProduceExamEffectType.ExamLessonDependParameterBuff:
                est_pb = max(self.state.est_param_buff, 10.0 if late else 3.0)
                return est_pb * (v1 / 1000.0) * cnt * pmult * w_param

            case ProduceExamEffectType.ExamLessonDependExamReview:
                est_rev = max(self.state.est_review, 24.0 if late else 5.0)
                # Late-game Review nukes scale massively; dampen early so buffs stack first.
                phase_mult = 1.45 if late else 0.45
                return est_rev * (v1 / 1000.0) * cnt * pmult * w_param * phase_mult

            case ProduceExamEffectType.ExamLessonDependBlock:
                est_blk = max(float(genki), 22.0 if late else 6.0)
                phase_mult = 1.35 if late else 0.5
                return est_blk * (v1 / 1000.0) * cnt * pmult * w_param * phase_mult

            case ProduceExamEffectType.ExamLessonDependExamCardPlayAggressive:
                est_agg = max(self.state.est_aggressive, 14.0 if late else 4.0)
                phase_mult = 1.3 if late else 0.5
                return est_agg * (v1 / 1000.0) * cnt * pmult * w_param * phase_mult

            case ProduceExamEffectType.ExamLessonDependStamina:
                return max(float(hp), 12.0) * (v1 / 1000.0) * cnt * pmult * w_param

            case ProduceExamEffectType.ExamLessonFullPowerPoint:
                est_fp = max(self.state.est_full_power_pt, 12.0 if late else 4.0)
                extra_scale = 1.0 + (est_fp * (v2 / 1000.0) / 10.0 if v2 > 0 else 0.0)
                return (v1 + est_fp * (v2 / 1000.0)) * cnt * pmult * extra_scale * w_param * (1.2 if late else 0.65)

            case ProduceExamEffectType.ExamMultipleEnthusiasticLesson:
                est_ent = max(self.state.est_enthusiastic, 8.0 if self.state.est_stance == 'concentration' else 2.0)
                ent_mult = 1.0 + (v2 / 1000.0 if v2 > 0 else 1.0)
                return (v1 + est_ent * ent_mult) * cnt * pmult * w_param

            case ProduceExamEffectType.ExamLessonDependBlockConsumptionSum:
                est_cb = max(self.state.est_consumed_block, 30.0 if late else 6.0)
                return est_cb * (v1 / 1000.0) * cnt * pmult * w_param

            case ProduceExamEffectType.ExamLessonDependPlayCardCountSum:
                est_plays = max(float(self.state.cards_played_total), 10.0 if late else 3.0)
                return est_plays * max(1.0, v1 / 100.0) * cnt * pmult * w_param

            case ProduceExamEffectType.ExamLessonDependStaminaConsumptionSum:
                return max(15.0 if late else 4.0, float(self.state.cards_played_total * 2)) * (v1 / 1000.0) * cnt * pmult * w_param

            case ProduceExamEffectType.ExamLessonPerSearchCount:
                return max(3, self.state.cards_played_total // 2) * max(1.0, v1 / 100.0) * pmult * w_param

            case ProduceExamEffectType.ExamLessonDependBlockAndSearchCount:
                est_blk = max(float(genki), 16.0 if late else 5.0)
                return est_blk * max(0.2, v2 / 1000.0) * pmult * w_param

            # ── Action Economy & Deck Manipulation ──────────────────────────
            case ProduceExamEffectType.ExamExtraTurn:
                return max(self._w(archetype, remaining_turns, 'ExamExtraTurn'), 45000.0)

            case ProduceExamEffectType.ExamPlayableValueAdd:
                w = self._w(archetype, remaining_turns, 'PlayableValueAdd')
                if remaining_turns <= 1 and playable_count >= 2:
                    # Free extra action on final turn lets us fire another finisher!
                    w = max(w, 9000.0)
                elif playable_count <= 1 and not any(
                    pe.produce_exam_effect is not None
                    and pe.produce_exam_effect.effect_type
                    in (ProduceExamEffectType.ExamCardDraw, ProduceExamEffectType.ExamHandGraveCountCardDraw)
                    for pe in card.play_effects
                ):
                    w *= 0.35
                return cnt * w

            case ProduceExamEffectType.ExamCardDraw:
                w = self._w(archetype, remaining_turns, 'DrawCardCount')
                if remaining_turns <= 1 and has_playable_add:
                    w = max(w, 2500.0)
                return max(1, v1) * w

            case ProduceExamEffectType.ExamHandGraveCountCardDraw:
                w = self._w(archetype, remaining_turns, 'DrawCardCount')
                if remaining_turns <= 1 and has_playable_add:
                    w = max(w, 2000.0)
                return 3.0 * w

            case ProduceExamEffectType.ExamCardSearchEffectPlayCountBuff:
                # Double-cast next card (e.g. 国民的アイドル): huge when another card can follow!
                if playable_count >= 2 or has_playable_add or eff_turns >= 2:
                    return 16500.0 * cnt
                return 1000.0

            case ProduceExamEffectType.ExamCardMove:
                pos = eff.move_position_type or ''
                if pos == 'ProduceCardMovePositionType_Hold':
                    return max(self._w(archetype, remaining_turns, 'HoldCount'), 3000.0)
                if pos == 'ProduceCardMovePositionType_Hand':
                    return max(self._w(archetype, remaining_turns, 'DrawCardCount') * 1.4, 3500.0)
                if pos == 'ProduceCardMovePositionType_DeckFirst':
                    return max(self._w(archetype, remaining_turns, 'DrawCardCount') * 0.8, 1800.0)
                if pos == 'ProduceCardMovePositionType_Lost':
                    return 2200.0 if remaining_turns >= 4 else 200.0
                return 600.0

            case ProduceExamEffectType.ExamForcePlayCardSearch:
                return 14000.0 if remaining_turns >= 2 else 9000.0

            case ProduceExamEffectType.ExamForcePlayCardSearchWithCost:
                return 7500.0 if hp >= 8 else 1500.0

            case ProduceExamEffectType.ExamCardCreateSearch:
                return 7000.0 if remaining_turns >= 3 else 2500.0

            case ProduceExamEffectType.ExamCardDuplicate:
                return 6500.0 if remaining_turns >= 3 else 1500.0

            case ProduceExamEffectType.ExamCardCreateId:
                target_cat = get_card_category(eff._target_produce_card_id or '')
                if target_cat == 'ProduceCardCategory_Trouble':
                    # Generates 眠気/trouble: real mild deck-pollution cost, outweighed by +1 action/draw!
                    return -2200.0 if remaining_turns >= 4 else -500.0
                return 4500.0 if remaining_turns >= 3 else 1200.0

            case ProduceExamEffectType.ExamCardUpgrade:
                return 2800.0 if remaining_turns >= 3 else 800.0

            case ProduceExamEffectType.ExamSearchPlayCardStaminaConsumptionChange:
                return 3200.0 * cnt if remaining_turns >= 2 else 600.0

            case ProduceExamEffectType.ExamItemFireLimitAdd:
                return 8000.0 if remaining_turns >= 3 else 1000.0

            case ProduceExamEffectType.ExamMetamorphose:
                return max(self._w(archetype, remaining_turns, 'ExamMetamorphose'), 5000.0 if remaining_turns >= 3 else 1500.0)

            # ── Logic: 好印象 (Review) & やる気 (Aggressive) & 元気 (Block) ───
            case ProduceExamEffectType.ExamReview:
                return max(1, v1) * self._w(archetype, remaining_turns, 'ExamReview')

            case ProduceExamEffectType.ExamReviewAdditive:
                w = self._w(archetype, remaining_turns, 'ExamReviewAdditive')
                return max(1.0, v1 / 500.0) * w * (1.2 if turn < 0 else min(1.0, eff_turns / 3.0))

            case ProduceExamEffectType.ExamReviewMultiple:
                w = self._w(archetype, remaining_turns, 'ExamReviewMultiple')
                return max(1.0, v1 / 250.0) * w * (1.3 if turn < 0 else 1.0)

            case ProduceExamEffectType.ExamReviewValueMultiple:
                est_rev = max(self.state.est_review, 10.0 if remaining_turns <= 5 else 4.0)
                return est_rev * (v1 / 1000.0) * max(self._w(archetype, remaining_turns, 'ExamReview'), 1200.0)

            case ProduceExamEffectType.ExamReviewCountAdd:
                return max(1, v1) * self._w(archetype, remaining_turns, 'ExamReviewCountAdd')

            case ProduceExamEffectType.ExamReviewDependExamBlock:
                est_blk = max(float(genki), 10.0)
                return est_blk * (v1 / 1000.0) * self._w(archetype, remaining_turns, 'ExamReview')

            case ProduceExamEffectType.ExamReviewDependExamCardPlayAggressive:
                est_agg = max(self.state.est_aggressive, 6.0)
                return est_agg * (v1 / 1000.0) * self._w(archetype, remaining_turns, 'ExamReview')

            case ProduceExamEffectType.ExamReviewPerSearchCount:
                return max(1.0, v1 / 1000.0) * 3.0 * self._w(archetype, remaining_turns, 'ExamReview')

            case ProduceExamEffectType.ExamReviewDependReviewConsumptionSum:
                return max(4.0, self.state.est_review * 0.5) * (v1 / 1000.0) * self._w(archetype, remaining_turns, 'ExamReview')

            case ProduceExamEffectType.ExamCardPlayAggressive:
                return max(1, v1) * self._w(archetype, remaining_turns, 'ExamCardPlayAggressive')

            case ProduceExamEffectType.ExamAggressiveAdditive:
                return max(1.0, v1 / 500.0) * self._w(archetype, remaining_turns, 'ExamAggressiveAdditive')

            case ProduceExamEffectType.ExamAggressiveAdditiveFix:
                return max(1, v1) * max(self._w(archetype, remaining_turns, 'ExamAggressiveAdditive') * 0.4, 1200.0 if archetype == ProduceExamEffectType.ExamCardPlayAggressive else 200.0)

            case ProduceExamEffectType.ExamAggressiveValueMultiple:
                est_agg = max(self.state.est_aggressive, 8.0)
                return est_agg * (v1 / 1000.0) * max(self._w(archetype, remaining_turns, 'ExamCardPlayAggressive'), 1500.0)

            case ProduceExamEffectType.ExamBlock:
                w = self._w(archetype, remaining_turns, 'Block')
                if hp <= 8 and remaining_turns >= 2:
                    w = max(w, 650.0)
                return (v1 + self.state.est_aggressive) * w

            case ProduceExamEffectType.ExamBlockFix:
                w = self._w(archetype, remaining_turns, 'Block')
                if hp <= 8 and remaining_turns >= 2:
                    w = max(w, 650.0)
                return v1 * w

            case ProduceExamEffectType.ExamBlockAddMultipleAggressive:
                est_agg = max(self.state.est_aggressive, 5.0)
                scale = 1.0 + (v2 / 1000.0 if v2 > 0 else 1.0)
                return (v1 + est_agg * scale) * max(self._w(archetype, remaining_turns, 'Block'), 350.0)

            case ProduceExamEffectType.ExamBlockPerUseCardCount:
                est_plays = max(float(self.state.cards_played_total), 4.0)
                return est_plays * max(1, v1) * max(self._w(archetype, remaining_turns, 'Block'), 300.0)

            case ProduceExamEffectType.ExamBlockDependExamReview:
                est_rev = max(self.state.est_review, 8.0)
                return est_rev * (v1 / 1000.0) * max(self._w(archetype, remaining_turns, 'Block'), 300.0)

            case ProduceExamEffectType.ExamBlockDependBlockConsumptionSum:
                est_cb = max(self.state.est_consumed_block, 10.0)
                return est_cb * (v1 / 1000.0) * max(self._w(archetype, remaining_turns, 'Block'), 300.0)

            case ProduceExamEffectType.ExamBlockValueMultiple:
                est_blk = max(float(genki), 12.0)
                return est_blk * (v1 / 1000.0) * max(self._w(archetype, remaining_turns, 'Block'), 400.0)

            # ── Sense: 好調 / 絶好調 / 集中 ─────────────────────────────────
            case ProduceExamEffectType.ExamLessonBuff:
                return max(1, v1) * self._w(archetype, remaining_turns, 'ExamLessonBuff')

            case ProduceExamEffectType.ExamLessonBuffAdditive:
                return max(1.0, v1 / 250.0) * max(self._w(archetype, remaining_turns, 'ExamLessonBuffAdditive'), 3500.0 if archetype == ProduceExamEffectType.ExamLessonBuff else 1500.0)

            case ProduceExamEffectType.ExamLessonBuffAdditiveFix:
                return max(1, v1) * max(self._w(archetype, remaining_turns, 'ExamLessonBuff') * 0.7, 1200.0)

            case ProduceExamEffectType.ExamLessonBuffMultiple | ProduceExamEffectType.ExamLessonAddMultipleLessonBuff:
                est_lb = max(self.state.est_lesson_buff, 8.0)
                return est_lb * (v1 / 1000.0) * max(self._w(archetype, remaining_turns, 'ExamLessonBuff'), 1800.0)

            case ProduceExamEffectType.ExamLessonBuffDependParameterBuff:
                est_pb = max(self.state.est_param_buff, 6.0)
                return est_pb * (v1 / 1000.0) * self._w(archetype, remaining_turns, 'ExamLessonBuff')

            case ProduceExamEffectType.ExamLessonBuffPerSearchCount:
                return max(3, self.state.cards_played_total // 2) * max(1, v1) * self._w(archetype, remaining_turns, 'ExamLessonBuff')

            case ProduceExamEffectType.ExamParameterBuff:
                return max(1, turn) * self._w(archetype, remaining_turns, 'ExamParameterBuff')

            case ProduceExamEffectType.ExamParameterBuffMultiplePerTurn:
                w = self._w(archetype, remaining_turns, 'ParameterBuffMultiplePerTurn')
                synergy = 1.25 if self.state.est_param_buff >= 3 else 0.9
                return max(1, turn) * w * synergy

            case ProduceExamEffectType.ExamParameterBuffAdditive:
                return max(1.0, v1 / 250.0) * max(self._w(archetype, remaining_turns, 'ExamParameterBuffAdditive'), 3500.0 if archetype == ProduceExamEffectType.ExamParameterBuff else 1500.0)

            case ProduceExamEffectType.ExamParameterBuffAdditiveFix:
                return max(1, v1) * max(self._w(archetype, remaining_turns, 'ExamParameterBuff') * 0.65, 1200.0)

            case ProduceExamEffectType.ExamParameterBuffDependLessonBuff:
                est_lb = max(self.state.est_lesson_buff, 6.0)
                return est_lb * (v1 / 1000.0) * self._w(archetype, remaining_turns, 'ExamParameterBuff')

            case ProduceExamEffectType.ExamParameterBuffPerSearchCount:
                return max(2, self.state.cards_played_total // 2) * self._w(archetype, remaining_turns, 'ExamParameterBuff')

            case ProduceExamEffectType.ExamLessonValueMultiple:
                w = self._w(archetype, remaining_turns, 'ExamLessonValueMultiple')
                base = max(w, 2400.0 if late else 1600.0)
                return max(1.0, v1 / 200.0) * base * min(eff_turns, 4) * 0.5

            case ProduceExamEffectType.ExamLessonValueMultipleDependReviewOrAggressive:
                return max(self._w(archetype, remaining_turns, 'ExamLessonValueMultipleDependReviewOrAggressive'), 2000.0)

            # ── Anomaly: 強気 / 温存 / 全力 / 熱意 ─────────────────────────
            case ProduceExamEffectType.ExamConcentration:
                w = self._w(archetype, remaining_turns, 'ExamConcentration') + self._w(archetype, remaining_turns, 'ExamConcentrationCount')
                if self.state.est_stance in ('preservation', 'over_preservation'):
                    # Leaving Preservation into Concentration triggers +1 action + 熱意 + 元気!
                    w += 14000.0
                elif self.state.est_stance == 'concentration':
                    w *= 0.25
                return w

            case ProduceExamEffectType.ExamPreservation | ProduceExamEffectType.ExamOverPreservation:
                w = self._w(archetype, remaining_turns, 'ExamPreservation') + self._w(archetype, remaining_turns, 'ExamPreservationCount')
                if et == ProduceExamEffectType.ExamOverPreservation or v1 >= 2:
                    w *= 1.35
                if remaining_turns <= 1:
                    w *= 0.1
                elif self.state.est_stance in ('preservation', 'over_preservation'):
                    w *= 0.25
                elif self.state.est_enthusiastic >= 5.0:
                    # Don't waste active 熱意 before attacking!
                    w *= 0.35
                return w

            case ProduceExamEffectType.ExamFullPower:
                return self._w(archetype, remaining_turns, 'ExamFullPower') + self._w(archetype, remaining_turns, 'ExamFullPowerCount')

            case ProduceExamEffectType.ExamFullPowerPoint:
                w = max(self._w(archetype, remaining_turns, 'ExamFullPowerPointTotal'), 1600.0 if archetype in (ProduceExamEffectType.ExamFullPower, ProduceExamEffectType.ExamConcentration) else 100.0)
                # Huge threshold bonus if this pushes FullPowerPoint >= 10!
                bonus = 6000.0 if (self.state.est_full_power_pt < 10 <= self.state.est_full_power_pt + v1) else 0.0
                return max(1, v1) * w + bonus

            case ProduceExamEffectType.ExamFullPowerPointAdditive:
                return max(1.0, v1 / 500.0) * max(self._w(archetype, remaining_turns, 'ExamFullPowerPointAdditive'), 3500.0 if archetype == ProduceExamEffectType.ExamFullPower else 800.0)

            case ProduceExamEffectType.ExamFullPowerLessonMultipleAdditive:
                return max(1.0, v1 / 200.0) * max(self._w(archetype, remaining_turns, 'ExamFullPowerLessonMultipleAdditive'), 4500.0 if archetype == ProduceExamEffectType.ExamFullPower else 1200.0)

            case ProduceExamEffectType.ExamConcentrationLessonMultipleAdditive:
                return max(1.0, v1 / 200.0) * max(self._w(archetype, remaining_turns, 'ExamConcentrationLessonMultipleAdditive'), 4500.0 if archetype == ProduceExamEffectType.ExamConcentration else 1200.0)

            case ProduceExamEffectType.ExamEnthusiasticAdditive:
                w = max(self._w(archetype, remaining_turns, 'ExamEnthusiasticAdditive'), 900.0 if archetype in (ProduceExamEffectType.ExamConcentration, ProduceExamEffectType.ExamFullPower) else 100.0)
                return max(1, v1) * w

            case ProduceExamEffectType.ExamEnthusiasticMultiple:
                w = max(self._w(archetype, remaining_turns, 'ExamEnthusiasticMultiple'), 2500.0 if archetype in (ProduceExamEffectType.ExamConcentration, ProduceExamEffectType.ExamFullPower) else 200.0)
                return max(1.0, v1 / 500.0) * w

            case ProduceExamEffectType.ExamEnthusiasticTurnAdd:
                return 3500.0 if self.state.est_enthusiastic > 0 else 1200.0

            case ProduceExamEffectType.StanceLock:
                return self._w(archetype, remaining_turns, 'StanceLock')

            case ProduceExamEffectType.ExamStanceReset:
                return -1500.0 if self.state.est_stance == 'full_power' else 0.0

            # ── Recursive Status Enchants, Timers, Encore, Grow ────────────
            case ProduceExamEffectType.ExamStatusEnchant:
                if depth >= 2:
                    return 800.0
                enc_id = eff._produce_exam_status_enchant_id or ''
                spec = get_status_enchant(enc_id)
                if spec is None or not spec.effect_ids:
                    return 2500.0 if remaining_turns >= 4 else 600.0
                expected_fires = self._estimate_enchant_triggers(
                    remaining_turns=remaining_turns,
                    effect_turn=turn,
                    effect_count=_default(eff.effect_count, 0),
                    phases=spec.trigger_phases,
                    rem_limit=spec.remaining_turn_limit,
                )
                if expected_fires <= 0:
                    return 0.0
                inner_total = 0.0
                # Evaluate end-game triggered enchants (like 自慢のお姉ちゃんだぞ remaining_turn<=3)
                # at their actual trigger window rather than current early turn!
                eval_turn = (
                    min(remaining_turns, spec.remaining_turn_limit)
                    if spec.remaining_turn_limit is not None
                    else max(1, remaining_turns - 1)
                )
                for inner_id in spec.effect_ids:
                    inner_eff = get_exam_effect(inner_id)
                    if inner_eff is None or inner_eff.effect_type is None:
                        continue
                    inner_total += self._score_effect(
                        inner_eff,
                        archetype=archetype,
                        remaining_turns=eval_turn,
                        hp=hp,
                        genki=genki,
                        playable_count=playable_count,
                        has_playable_add=has_playable_add,
                        card=card,
                        depth=depth + 1,
                    )
                return inner_total * expected_fires * 0.72

            case ProduceExamEffectType.ExamStatusEnchantEncore:
                if depth >= 2:
                    return 0.0
                recasts = min(cnt, max(0, remaining_turns - 1))
                if recasts <= 0:
                    return 0.0
                own_base = 0.0
                for pe in card.play_effects:
                    if (
                        pe.produce_exam_effect is not None
                        and pe.produce_exam_effect.effect_type is not None
                        and pe.produce_exam_effect.effect_type != ProduceExamEffectType.ExamStatusEnchantEncore
                    ):
                        own_base += self._score_effect(
                            pe.produce_exam_effect,
                            archetype=archetype,
                            remaining_turns=max(1, remaining_turns - 1),
                            hp=hp,
                            genki=genki,
                            playable_count=playable_count,
                            has_playable_add=has_playable_add,
                            card=card,
                            depth=depth + 1,
                        )
                return max(own_base, 2500.0) * recasts * 0.65

            case ProduceExamEffectType.ExamEffectTimer | ProduceExamEffectType.ExamEffectTimerEndTurn:
                delay = max(0, v1)
                # If the timer triggers AFTER the exam ends, it's worthless!
                if remaining_turns <= delay:
                    return 0.0
                if depth >= 2:
                    return 1200.0
                chained = resolve_chained_effect(eff)
                if chained is None or chained.effect_type is None:
                    return 2200.0 if remaining_turns > delay else 0.0
                trigger_turn = max(1, remaining_turns - delay)
                return (
                    self._score_effect(
                        chained,
                        archetype=archetype,
                        remaining_turns=trigger_turn,
                        hp=hp,
                        genki=genki,
                        playable_count=playable_count,
                        has_playable_add=has_playable_add,
                        card=card,
                        depth=depth + 1,
                    )
                    * cnt
                    * 0.85
                )

            case ProduceExamEffectType.ExamAddGrowEffect:
                gids = parse_id_list(eff._produce_card_grow_effect_ids)
                if not gids:
                    return 1800.0 if remaining_turns >= 4 else 300.0
                grow_sum = sum(grow_effect_evaluation(archetype, remaining_turns, gid) for gid in gids)
                return grow_sum * (1.2 if remaining_turns >= 4 else 0.5)

            case ProduceExamEffectType.ExamEffectPerSearchCount:
                if depth >= 2:
                    return 0.0
                chained = resolve_chained_effect(eff)
                if chained is None or chained.effect_type is None:
                    return 0.0
                return self._score_effect(
                    chained,
                    archetype=archetype,
                    remaining_turns=remaining_turns,
                    hp=hp,
                    genki=genki,
                    playable_count=playable_count,
                    has_playable_add=has_playable_add,
                    card=card,
                    depth=depth + 1,
                ) * 2.0

            # ── Stamina Management, Anti-Debuff, & Negative Effects ─────────
            case ProduceExamEffectType.ExamStaminaConsumptionDown:
                return max(1, min(eff_turns, 4)) * self._w(archetype, remaining_turns, 'ExamStaminaConsumptionDown') * 0.5

            case ProduceExamEffectType.ExamStaminaConsumptionDownFix:
                return max(1, v1) * self._w(archetype, remaining_turns, 'ExamStaminaConsumptionDownFix') * 0.5

            case ProduceExamEffectType.ExamAntiDebuff:
                # Dampen slightly vs Bandai's huge 15k weight so it doesn't distort non-debuff fights,
                # while keeping アイドル魂 very strong early/mid.
                return self._w(archetype, remaining_turns, 'ExamAntiDebuff') * 0.35

            case ProduceExamEffectType.ExamDebuffRecover:
                return 1800.0 if remaining_turns >= 2 else 200.0

            case ProduceExamEffectType.ExamStaminaRecoverFix:
                missing_hp = max(0, 20 - hp)
                effective_heal = min(max(1, v1), max(1, missing_hp))
                w = max(self._w(archetype, remaining_turns, 'Stamina'), 200.0 if not self.is_exam else 80.0)
                return effective_heal * w * (1.4 if hp <= 10 else 0.4)

            case ProduceExamEffectType.ExamStaminaRecoverMultiple:
                w = max(self._w(archetype, remaining_turns, 'Stamina'), 200.0 if not self.is_exam else 80.0)
                return max(1.0, v1 / 100.0) * w * (1.4 if hp <= 10 else 0.35)

            case ProduceExamEffectType.ExamStaminaConsumptionAdd | ProduceExamEffectType.ExamStaminaConsumptionAddFix:
                return self._w(archetype, remaining_turns, 'ExamStaminaConsumptionAdd') * (0.3 if late else 0.7)

            case ProduceExamEffectType.ExamBuffConsumptionAdd:
                return min(self._w(archetype, remaining_turns, 'ExamBuffConsumptionAdd'), -1500.0)

            case ProduceExamEffectType.ExamBlockRestriction:
                return self._w(archetype, remaining_turns, 'ExamBlockRestriction') * (0.2 if late else 0.65)

            case ProduceExamEffectType.ExamBlockAddDown | ProduceExamEffectType.ExamBlockDown:
                return min(self._w(archetype, remaining_turns, 'ExamBlockAddDown'), -1200.0) * (0.25 if late else 0.7)

            case ProduceExamEffectType.ExamStaminaDamage | ProduceExamEffectType.ExamStaminaReduce | ProduceExamEffectType.ExamStaminaReduceFix:
                if remaining_turns <= 1 and self.is_exam:
                    return -200.0
                return -max(1, v1 if v1 <= 50 else 5) * max(self._w(archetype, remaining_turns, 'Stamina'), 200.0)

            case ProduceExamEffectType.ExamStaminaRecoverRestriction:
                return -800.0 if hp <= 12 else -100.0

            case ProduceExamEffectType.ExamLessonValueMultipleDown:
                return -max(1.0, v1 / 100.0) * (3500.0 if late else 1200.0)

            case ProduceExamEffectType.ExamReviewReduce:
                return -max(1, v1) * self._w(archetype, remaining_turns, 'ExamReview')

            case ProduceExamEffectType.ExamAggressiveReduce:
                return -max(1, v1) * self._w(archetype, remaining_turns, 'ExamCardPlayAggressive')

            case ProduceExamEffectType.ExamLessonBuffReduce:
                return -max(1, v1) * self._w(archetype, remaining_turns, 'ExamLessonBuff')

            case ProduceExamEffectType.ExamParameterBuffReduce:
                return -max(1, v1) * self._w(archetype, remaining_turns, 'ExamParameterBuff')

            case ProduceExamEffectType.ExamParameterBuffMultiplePerTurnReduce:
                return -max(1, v1) * self._w(archetype, remaining_turns, 'ParameterBuffMultiplePerTurn')

            case ProduceExamEffectType.ExamFullPowerPointReduce | ProduceExamEffectType.ExamFullPowerPointReduceCancellable:
                return -max(1, v1) * max(self._w(archetype, remaining_turns, 'ExamFullPowerPointTotal'), 400.0)

            case (
                ProduceExamEffectType.ExamGimmickSlump
                | ProduceExamEffectType.ExamGimmickParameterDebuff
                | ProduceExamEffectType.ExamGimmickLessonDebuff
                | ProduceExamEffectType.ExamGimmickSleepy
                | ProduceExamEffectType.ExamGimmickPlayCardLimit
                | ProduceExamEffectType.ExamGimmickStartTurnCardDrawDown
                | ProduceExamEffectType.ExamPanic
            ):
                return -4000.0

            case _:
                assert_never(et)

    @staticmethod
    def _estimate_enchant_triggers(
        *,
        remaining_turns: int,
        effect_turn: int,
        effect_count: int,
        phases: tuple[str, ...],
        rem_limit: int | None,
    ) -> float:
        # Window of remaining turns during which the enchant can fire
        if rem_limit is not None:
            window = min(remaining_turns, rem_limit)
        elif effect_turn > 0:
            window = min(remaining_turns, effect_turn)
        else:
            window = remaining_turns

        if any('StartTurn' in p for p in phases):
            # StartTurn won't fire on the current turn
            window = max(0, window - 1)

        if window <= 0:
            return 0.0

        # CardPlay / BuffUp / StanceChange triggers fire roughly 1-1.5x per turn
        if any('CardPlay' in p or 'Up' in p or 'Stance' in p or 'Consume' in p for p in phases):
            est = float(window) * 1.15
        elif any('Skip' in p for p in phases):
            est = 0.25
        else:
            est = float(window)

        if effect_count > 0:
            est = min(est, float(effect_count))
        return est


def _card_all_effect_types(card: SkillCard) -> set[ProduceExamEffectType]:
    """Collect direct + 1-hop status-enchant / timer effect types for archetype purity checks."""
    found: set[ProduceExamEffectType] = set()
    for pe in card.play_effects:
        eff = pe.produce_exam_effect
        if eff is None or eff.effect_type is None:
            continue
        found.add(eff.effect_type)
        if eff.effect_type == ProduceExamEffectType.ExamStatusEnchant and eff._produce_exam_status_enchant_id:
            spec = get_status_enchant(eff._produce_exam_status_enchant_id)
            if spec:
                for eid in spec.effect_ids:
                    inner = get_exam_effect(eid)
                    if inner and inner.effect_type:
                        found.add(inner.effect_type)
        elif eff.effect_type in (
            ProduceExamEffectType.ExamEffectTimer,
            ProduceExamEffectType.ExamEffectTimerEndTurn,
        ):
            chained = resolve_chained_effect(eff)
            if chained and chained.effect_type:
                found.add(chained.effect_type)
    return found


_REVIEW_EFFECTS = frozenset({
    ProduceExamEffectType.ExamReview,
    ProduceExamEffectType.ExamReviewAdditive,
    ProduceExamEffectType.ExamReviewMultiple,
    ProduceExamEffectType.ExamReviewValueMultiple,
    ProduceExamEffectType.ExamReviewCountAdd,
    ProduceExamEffectType.ExamReviewDependExamBlock,
    ProduceExamEffectType.ExamReviewDependExamCardPlayAggressive,
    ProduceExamEffectType.ExamReviewPerSearchCount,
    ProduceExamEffectType.ExamReviewDependReviewConsumptionSum,
    ProduceExamEffectType.ExamLessonDependExamReview,
    ProduceExamEffectType.ExamBlockDependExamReview,
})

_GENKI_NUKE_EFFECTS = frozenset({
    ProduceExamEffectType.ExamLessonDependBlock,
    ProduceExamEffectType.ExamLessonDependExamCardPlayAggressive,
    ProduceExamEffectType.ExamLessonDependBlockConsumptionSum,
    ProduceExamEffectType.ExamLessonDependBlockAndSearchCount,
})

_AGGRESSIVE_GENKI_EFFECTS = frozenset({
    ProduceExamEffectType.ExamCardPlayAggressive,
    ProduceExamEffectType.ExamAggressiveAdditive,
    ProduceExamEffectType.ExamAggressiveAdditiveFix,
    ProduceExamEffectType.ExamAggressiveValueMultiple,
    ProduceExamEffectType.ExamBlock,
    ProduceExamEffectType.ExamBlockFix,
    ProduceExamEffectType.ExamBlockAddMultipleAggressive,
    ProduceExamEffectType.ExamBlockPerUseCardCount,
    ProduceExamEffectType.ExamBlockDependBlockConsumptionSum,
    ProduceExamEffectType.ExamBlockValueMultiple,
    ProduceExamEffectType.ExamLessonDependBlock,
    ProduceExamEffectType.ExamLessonDependExamCardPlayAggressive,
    ProduceExamEffectType.ExamLessonDependBlockConsumptionSum,
    ProduceExamEffectType.ExamLessonDependBlockAndSearchCount,
})

_UNIVERSAL_TEMPO_EFFECTS = frozenset({
    ProduceExamEffectType.ExamExtraTurn,
    ProduceExamEffectType.ExamPlayableValueAdd,
    ProduceExamEffectType.ExamCardDraw,
    ProduceExamEffectType.ExamHandGraveCountCardDraw,
    ProduceExamEffectType.ExamCardSearchEffectPlayCountBuff,
})


def evaluate_card_for_draft(
    card: SkillCard,
    *,
    archetype: ProduceExamEffectType | None = None,
    skin_id: str | None = None,
) -> float:
    """Static card quality estimator for drafting (archetype-accurate state + zero Genki/Shield leaks)."""
    eff_archetype = archetype or resolve_archetype(skin_id, card.plan_type)
    strat = ExpertSystemStrategy(is_exam=True)
    # Use archetype-accurate HP/Genki/Buff snapshots so off-archetype nukes (e.g. Genki-nukes in Review)
    # NEVER receive inflated phantom scores from fake high Genki/Aggressive!
    is_review_arch = eff_archetype == ProduceExamEffectType.ExamReview
    is_agg_arch = eff_archetype == ProduceExamEffectType.ExamCardPlayAggressive

    early = strat.evaluate_card(
        card,
        remaining_turns=6,
        hp=22,
        genki=3 if is_review_arch else 10,
        playable_count=3,
        archetype_override=eff_archetype,
        skin_id_override=skin_id,
        ignore_hold_override=True,
    )
    strat.state.est_review = 25.0 if is_review_arch else 1.0
    strat.state.est_aggressive = 1.0 if is_review_arch else (16.0 if is_agg_arch else 4.0)
    strat.state.est_lesson_buff = 12.0 if not (is_review_arch or is_agg_arch) else 0.0
    strat.state.est_param_buff = 8.0 if not (is_review_arch or is_agg_arch) else 0.0
    late = strat.evaluate_card(
        card,
        remaining_turns=2,
        hp=20,
        genki=4 if is_review_arch else (24 if is_agg_arch else 10),
        playable_count=3,
        archetype_override=eff_archetype,
        skin_id_override=skin_id,
        ignore_hold_override=True,
    )
    score = max(early, late)

    # Strict single-archetype purity guard:
    # NEVER allow Genki-nukes (元气弹) or pure Shield/Aggressive (叠盾/干劲) cards to bypass via +1 action/Draw!
    pitem_card_ids: set[str] = set()
    if skin_id:
        for spec in get_idol_pitem_triggers(skin_id):
            pitem_card_ids.update(spec.target_card_ids)

    if card._id not in pitem_card_ids:
        etypes = _card_all_effect_types(card)
        has_review = bool(etypes & _REVIEW_EFFECTS)
        has_genki_nuke = bool(etypes & _GENKI_NUKE_EFFECTS)
        has_agg_shield = bool(etypes & _AGGRESSIVE_GENKI_EFFECTS)
        has_extra_turn = ProduceExamEffectType.ExamExtraTurn in etypes
        has_pure_tempo = bool(etypes & _UNIVERSAL_TEMPO_EFFECTS) and not has_agg_shield

        if is_review_arch:
            # 1. Hard-ban ALL 元气弹 / 干劲斩杀 cards with no Review effect (even if they draw/+1 action!)
            if has_genki_nuke and not has_review:
                score -= 110000.0
            # 2. Hard-ban Logic-plan pure 叠盾 / 干劲 cards with no Review effect (except pure ExtraTurn)
            elif card.plan_type != 'ProducePlanType_Common' and not has_review and not has_extra_turn and not has_pure_tempo:
                score -= 95000.0
            # 3. Demote Common pure-shield cards that lack +1 action/draw
            elif card.plan_type == 'ProducePlanType_Common' and has_agg_shield and not has_review and not (etypes & _UNIVERSAL_TEMPO_EFFECTS):
                score -= 35000.0
        elif is_agg_arch:
            if has_review and not has_agg_shield and not has_extra_turn:
                score -= 75000.0
            elif card.plan_type != 'ProducePlanType_Common' and not has_agg_shield and not has_extra_turn and not bool(etypes & _UNIVERSAL_TEMPO_EFFECTS):
                score -= 60000.0

    return score
