"""Zero-PyTorch Lightweight Determinized PUCT-MCTS for Live ONNX RL Inference.

Runs 32-48 determinized forward rollouts (~15-30 ms total on CPU via `onnxruntime`)
starting from the exact live hand & HUD state:
- Solves intra-turn +1 playable action chains (`思い出し笑い` -> Kotone P-item ->
  `止められない想い` -> `自慢のお姉ちゃんだぞ`, `オトメゴコロ` -> `みんな大好き`)
  deterministically using real `SkillCard` DB effects & detected `+/++` upgrade rows.
- Simulates multi-turn Good Impression auto-scoring, `-1` turn decay, Genki-first HP
  deduction, Kotone unique enchant, `悔しさの象徴` Dance +50% buff, and leaf value
  bootstrapping from the trained ONNX Actor-Critic model.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import random
from typing import Any

import numpy as np

from kaa.db.constants import ProduceExamEffectType
from kaa.db.skill_card import SkillCard

KOTONE_UNIQUE_CARD_ID = 'p_card-02-ido-3_100'
KOTONE_TRIGGER_CARD_ID = 'p_card-02-men-1_032'
STAT_MULTS = (2.1, 5.5, 4.3)  # Typical H.I.F. Qualify (Vo, Da, Vi) multipliers


@dataclass
class _SimState:
    total_turns: int
    remaining_turns: int
    turn_type: int
    hp: int
    max_hp: int
    genki: int
    review: float
    aggressive: float
    score: float
    playable_left: int
    cards_played_this_turn: int
    review_score_bonus: float
    review_gain_bonus: float
    score_mult_bonus: float
    stamina_down_turns: int
    kotone_pitem_charges: int
    kuyashisa_charges: int
    unique_enchant_active: bool
    timers_count: int
    hand: list[SkillCard]
    draw_pile: list[SkillCard]
    discard_pile: list[SkillCard]
    lost_count: int
    done: bool = False

    def clone(self) -> _SimState:
        return _SimState(
            total_turns=self.total_turns,
            remaining_turns=self.remaining_turns,
            turn_type=self.turn_type,
            hp=self.hp,
            max_hp=self.max_hp,
            genki=self.genki,
            review=self.review,
            aggressive=self.aggressive,
            score=self.score,
            playable_left=self.playable_left,
            cards_played_this_turn=self.cards_played_this_turn,
            review_score_bonus=self.review_score_bonus,
            review_gain_bonus=self.review_gain_bonus,
            score_mult_bonus=self.score_mult_bonus,
            stamina_down_turns=self.stamina_down_turns,
            kotone_pitem_charges=self.kotone_pitem_charges,
            kuyashisa_charges=self.kuyashisa_charges,
            unique_enchant_active=self.unique_enchant_active,
            timers_count=self.timers_count,
            hand=list(self.hand),
            draw_pile=list(self.draw_pile),
            discard_pile=list(self.discard_pile),
            lost_count=self.lost_count,
            done=self.done,
        )


def _card_stamina_cost(card: SkillCard, st: _SimState) -> tuple[int, int]:
    """Return (normal_stamina_cost, force_hp_cost)."""
    base = max(0, int(card.stamina or 0))
    if st.stamina_down_turns > 0 and base > 0:
        base = max(0, math.ceil(base * 0.5))
    force = max(0, int(card.force_stamina or 0))
    return base, force


def _is_card_playable(card: SkillCard, st: _SimState) -> bool:
    if 'Trouble' in str(card.category or ''):
        return False
    cost_type = str(card.cost_type or '')
    cost_val = int(card.cost_value or 0)
    if 'ExamReview' in cost_type and st.review < cost_val:
        return False
    if 'ExamCardPlayAggressive' in cost_type and st.aggressive < cost_val:
        return False
    if 'ExamBlock' in cost_type and st.genki < cost_val:
        return False
    normal_cost, force_cost = _card_stamina_cost(card, st)
    if force_cost > 0 and st.hp <= force_cost:
        return False
    hp_needed = max(0, normal_cost - st.genki) + force_cost
    return st.hp >= hp_needed


def _draw_cards(st: _SimState, n: int, rng: random.Random) -> None:
    for _ in range(n):
        if len(st.hand) >= 5:
            break
        if not st.draw_pile and st.discard_pile:
            st.draw_pile.extend(st.discard_pile)
            st.discard_pile.clear()
            rng.shuffle(st.draw_pile)
        if not st.draw_pile:
            break
        st.hand.append(st.draw_pile.pop())


def _end_turn(st: _SimState, rng: random.Random) -> None:
    # End-of-turn Good Impression auto-scoring & -1 decay
    turn_mult = STAT_MULTS[max(0, min(2, st.turn_type))]
    if st.review > 0:
        rev_pts = math.ceil(
            st.review * (1.0 + st.review_score_bonus) * turn_mult * (1.0 + st.score_mult_bonus)
        )
        st.score += rev_pts
        st.review = max(0.0, st.review - 1.0)
    # Discard remaining hand
    st.discard_pile.extend(st.hand)
    st.hand.clear()

    if st.remaining_turns <= 1:
        st.remaining_turns = 0
        st.done = True
        return

    st.remaining_turns -= 1
    st.playable_left = 1
    st.cards_played_this_turn = 0
    st.stamina_down_turns = max(0, st.stamina_down_turns - 1)
    st.score_mult_bonus = 0.0

    # Sample next turn attribute using Kotone H.I.F. Da/Vi/Vo distribution
    u = rng.random()
    st.turn_type = 1 if u < 0.45 else (2 if u < 0.75 else 0)
    if st.turn_type == 1 and st.kuyashisa_charges > 0:
        st.score_mult_bonus = 0.5
        st.kuyashisa_charges -= 1
    if st.unique_enchant_active:
        st.review += math.ceil(2.0 * (1.0 + st.review_gain_bonus))
    _draw_cards(st, 3, rng)


def _step_sim(st: _SimState, action: int, rng: random.Random) -> None:
    if st.done:
        return
    if action == 8 or action >= len(st.hand):
        # Skip turn restores +2 HP
        st.hp = min(st.max_hp, st.hp + 2)
        _end_turn(st, rng)
        return

    card = st.hand.pop(action)
    normal_cost, force_cost = _card_stamina_cost(card, st)
    if normal_cost > 0:
        absorbed = min(st.genki, normal_cost)
        st.genki -= absorbed
        st.hp = max(0, st.hp - (normal_cost - absorbed))
    if force_cost > 0:
        st.hp = max(0, st.hp - force_cost)

    cost_type = str(card.cost_type or '')
    cost_val = int(card.cost_value or 0)
    if 'ExamReview' in cost_type and cost_val > 0:
        st.review = max(0.0, st.review - cost_val)
    elif 'ExamBlock' in cost_type and cost_val > 0:
        st.genki = max(0, st.genki - cost_val)

    st.playable_left -= 1
    st.cards_played_this_turn += 1
    turn_mult = STAT_MULTS[max(0, min(2, st.turn_type))]
    total_mult = turn_mult * (1.0 + st.score_mult_bonus)

    if card._id == KOTONE_UNIQUE_CARD_ID:
        st.unique_enchant_active = True

    draw_req = 0
    for pe in card.play_effects:
        eff = pe.produce_exam_effect
        if eff is None or eff.effect_type is None:
            continue
        et = eff.effect_type
        v1 = float(eff.effect_value1 or 0)
        cnt = max(1, int(eff.effect_count or 1))
        if et == ProduceExamEffectType.ExamLesson:
            st.score += math.ceil(v1 * total_mult) * cnt
        elif et == ProduceExamEffectType.ExamLessonDependExamReview:
            base = st.review * (v1 / 1000.0) * (1.0 + st.review_score_bonus)
            st.score += math.ceil(base * total_mult) * cnt
        elif et == ProduceExamEffectType.ExamReview:
            st.review += math.ceil(v1 * (1.0 + st.review_gain_bonus))
        elif et == ProduceExamEffectType.ExamReviewValueMultiple:
            st.review = math.ceil(st.review * (1000.0 + v1) / 1000.0)
        elif et == ProduceExamEffectType.ExamReviewMultiple:
            st.review_score_bonus = min(1.5, st.review_score_bonus + v1 / 1000.0)
        elif et == ProduceExamEffectType.ExamReviewAdditive:
            st.review_gain_bonus = min(1.5, st.review_gain_bonus + v1 / 1000.0)
        elif et in (ProduceExamEffectType.ExamBlock, ProduceExamEffectType.ExamBlockFix):
            gain = v1 + (st.aggressive if et == ProduceExamEffectType.ExamBlock else 0.0)
            st.genki += int(max(0.0, gain))
        elif et == ProduceExamEffectType.ExamCardPlayAggressive:
            st.aggressive += v1
        elif et in (
            ProduceExamEffectType.ExamCardDraw,
            ProduceExamEffectType.ExamHandGraveCountCardDraw,
        ):
            draw_req += max(1, int(v1))
        elif et == ProduceExamEffectType.ExamPlayableValueAdd:
            st.playable_left += max(1, int(v1))
        elif et == ProduceExamEffectType.ExamStaminaConsumptionDown:
            st.stamina_down_turns += max(1, int(eff.effect_turn or 2))
        elif et == ProduceExamEffectType.ExamStaminaRecoverFix:
            st.hp = min(st.max_hp, st.hp + int(max(0.0, v1)))
        elif et == ProduceExamEffectType.ExamEffectTimer:
            st.timers_count = min(3, st.timers_count + 1)

    # Kotone Campus mode!! P-item: 思い出し笑い triggers +3 Review & +1 action (up to 3×)
    if card._id == KOTONE_TRIGGER_CARD_ID and st.kotone_pitem_charges > 0:
        st.kotone_pitem_charges -= 1
        st.review += math.ceil(3.0 * (1.0 + st.review_gain_bonus))
        st.playable_left += 1

    move = str(card.play_move_position_type or '')
    if 'Lost' in move:
        st.lost_count += 1
    else:
        st.discard_pile.append(card)

    if draw_req > 0:
        _draw_cards(st, draw_req, rng)

    if st.playable_left <= 0:
        _end_turn(st, rng)


def _encode_sim_state(st: _SimState, encode_card_fn: Any) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    g = np.zeros(36, dtype=np.float32)
    tot = float(max(1, st.total_turns))
    rem = float(max(1, st.remaining_turns))
    turn_idx = max(1.0, tot - rem + 1.0)
    g[0] = turn_idx / tot
    g[1] = rem / tot
    g[2] = tot / 16.0
    g[3 + max(0, min(2, st.turn_type))] = 1.0
    rem_after = max(0.0, rem - 1.0)
    g[6] = (rem_after * 0.25) / 12.0
    g[7] = (rem_after * 0.45) / 12.0
    g[8] = (rem_after * 0.30) / 12.0
    g[9] = STAT_MULTS[st.turn_type] / 10.0
    g[10] = STAT_MULTS[0] / 10.0
    g[11] = STAT_MULTS[1] / 10.0
    g[12] = STAT_MULTS[2] / 10.0
    g[13] = float(st.hp) / max(1.0, float(st.max_hp))
    g[14] = float(st.hp) / 50.0
    g[15] = min(3.0, float(st.genki) / 25.0)
    g[16] = min(4.0, float(st.review) / 30.0)
    g[17] = min(3.0, float(st.aggressive) / 15.0)
    g[18] = math.log1p(max(0.0, float(st.score))) / 12.0
    g[19] = min(3.0, float(st.playable_left) / 2.0)
    g[20] = min(2.0, float(st.cards_played_this_turn) / 3.0)
    g[21] = min(3.0, float(st.score_mult_bonus))
    g[22] = min(2.0, float(st.review_score_bonus + st.review_gain_bonus))
    g[23] = 1.0 if st.stamina_down_turns > 0 else 0.0
    g[26] = float(st.kotone_pitem_charges) / 3.0
    g[27] = float(st.kuyashisa_charges) / 3.0
    g[28] = 1.0 if st.unique_enchant_active else 0.0
    g[29] = min(1.0, float(st.timers_count) / 3.0)
    g[30] = float(len(st.draw_pile)) / 20.0
    g[31] = float(len(st.discard_pile)) / 20.0
    g[32] = float(st.lost_count) / 15.0
    g[33] = 0.12 if st.kotone_pitem_charges > 0 else 0.04
    g[34] = 0.0 if st.unique_enchant_active else 0.10
    g[35] = 0.65

    slot_obs = np.zeros((9, 20), dtype=np.float32)
    mask = np.zeros((9,), dtype=np.float32)
    for i, c in enumerate(st.hand[:5]):
        avail = _is_card_playable(c, st)
        slot_obs[i] = encode_card_fn(c, avail)
        if avail:
            mask[i] = 1.0
    slot_obs[8, 0] = 1.0
    slot_obs[8, 1] = 1.0
    slot_obs[8, 16] = 0.2
    mask[8] = 1.0
    return g, slot_obs, mask


@dataclass
class _Node:
    prior: float = 1.0
    visits: int = 0
    value_sum: float = 0.0
    children: dict[int, _Node] = field(default_factory=dict)

    @property
    def q(self) -> float:
        return self.value_sum / self.visits if self.visits > 0 else 0.0


class LiveMCTSSearcher:
    """Fast PUCT-MCTS powered by `onnxruntime` CPU inference (~15-30 ms per move)."""

    def __init__(
        self,
        session: Any,
        encode_card_fn: Any,
        *,
        num_simulations: int = 40,
        c_puct: float = 1.4,
        max_depth: int = 14,
        score_scale: float = 20000.0,
    ) -> None:
        self.session = session
        self.encode_card_fn = encode_card_fn
        self.num_simulations = num_simulations
        self.c_puct = c_puct
        self.max_depth = max_depth
        self.score_scale = score_scale

    def _eval_onnx(
        self,
        g: np.ndarray,
        s: np.ndarray,
        m: np.ndarray,
    ) -> tuple[np.ndarray, float]:
        logits, val = self.session.run(
            ['masked_logits', 'value'],
            {
                'global_obs': g[None, :],
                'slot_obs': s[None, :, :],
                'action_mask': m[None, :],
            },
        )
        lg = logits[0] - float(np.max(logits[0]))
        probs = np.exp(lg) * m
        tot = float(probs.sum())
        if tot > 0:
            probs /= tot
        return probs, float(val[0])

    def search(
        self,
        *,
        root_state: _SimState,
        root_priors: np.ndarray,
        root_mask: np.ndarray,
        seed: int | None = None,
    ) -> tuple[int, dict[int, int], dict[int, float]]:
        legal = [int(a) for a in np.flatnonzero(root_mask)]
        if len(legal) <= 1:
            a0 = legal[0] if legal else 8
            return a0, {a0: 1}, {a0: 0.0}

        rng = random.Random(seed)
        root = _Node()
        for a in legal:
            root.children[a] = _Node(prior=max(1e-4, float(root_priors[a])))

        for _ in range(self.num_simulations):
            st = root_state.clone()
            if len(st.draw_pile) > 1:
                rng.shuffle(st.draw_pile)
            self._simulate(root, st, rng, depth=0)

        best_a = max(
            root.children.items(),
            key=lambda kv: (kv[1].visits, kv[1].q),
        )[0]
        visits = {a: ch.visits for a, ch in root.children.items()}
        q_vals = {a: round(ch.q, 4) for a, ch in root.children.items()}
        return int(best_a), visits, q_vals

    def _terminal_value(self, score: float) -> float:
        norm = float(score) / self.score_scale
        # Match convex v2 Value head scale (target=16,000, power=2.0)
        excess = max(0.0, (float(score) - 16000.0) / self.score_scale)
        return norm + excess * excess

    def _simulate(self, node: _Node, st: _SimState, rng: random.Random, depth: int) -> float:
        if st.done:
            return self._terminal_value(st.score)

        if not node.children or depth >= self.max_depth:
            g, s, m = _encode_sim_state(st, self.encode_card_fn)
            priors, val = self._eval_onnx(g, s, m)
            if not node.children and depth < self.max_depth:
                for a in np.flatnonzero(m):
                    node.children[int(a)] = _Node(prior=max(1e-4, float(priors[a])))
            return float(val)

        sqrt_n = math.sqrt(max(1, node.visits))
        best_a = -1
        best_ucb = -1e18
        for a, ch in node.children.items():
            ucb = ch.q + self.c_puct * ch.prior * sqrt_n / (1 + ch.visits)
            if ucb > best_ucb:
                best_ucb = ucb
                best_a = a

        child = node.children[best_a]
        _step_sim(st, best_a, rng)
        v = self._simulate(child, st, rng, depth + 1)
        child.visits += 1
        child.value_sum += v
        if depth == 0:
            node.visits += 1
            node.value_sum += v
        return v
