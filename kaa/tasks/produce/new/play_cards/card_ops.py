"""Data-driven Skill Card Enhance / Removal / Change & H.I.F. P-Item Customize Intelligence.

Replaces upstream blind `cards[0]` / `index=0` placeholder logic with:
1. Full-grid card recognition using `match_card_region()` (same crop math as `CardSelectContext`).
2. Exact DB Upgrade Delta scoring (`score_card_for_enhance`): looks up `(card._id, upgrade_count + 1)`
   in `game.db` and computes true `+` upgrade power spike (e.g. Kotone's `自慢のお姉ちゃんだぞ`
   140% -> 180%, `思い出し笑い`, `輝くキミへ`, `みんな大好き`) while strictly avoiding wasting
   upgrades on `基本` white cards or off-archetype junk.
3. Smart deck-compression scoring (`score_card_for_removal`): deletes Trouble cards first,
   then repeatable `基本` white cards, then off-archetype cards, while hard-protecting
   idol unique cards, P-item trigger cards, and core SSR/SR pieces.
4. OCR-driven H.I.F. P-item / Customize option scoring (`score_pitem_option_text`): favors
   guaranteed `レッスン終了時` / `以降の試験開始時` triggers, `強化済み`/`高確率でSSR`,
   targeted enhance/delete/copy, archetype synergy (`好印象`/etc.), and HP sustain.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import re
from typing import Any

from kotonebot import logging
from kotonebot.primitives import Rect

from kaa.db.auto_eval import get_idol_pitem_triggers, get_idol_stat_priority
from kaa.db.constants import ProduceExamEffectType
from kaa.db.skill_card import SkillCard
from kaa.tasks.produce.new.play_cards.expert_strategy import evaluate_card_for_draft

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _cards_by_id_upgrade() -> dict[tuple[str, int], SkillCard]:
    mapping: dict[tuple[str, int], SkillCard] = {}
    for c in SkillCard.all():
        key = (c._id, int(c.upgrade_count or 0))
        if key not in mapping:
            mapping[key] = c
    return mapping


def get_upgraded_card(card: SkillCard) -> SkillCard | None:
    """Return the `(card._id, upgrade_count + 1)` SkillCard from `game.db`, if any."""
    cur_up = int(card.upgrade_count or 0)
    return _cards_by_id_upgrade().get((card._id, cur_up + 1))


def _is_idol_unique(card: SkillCard) -> bool:
    return bool(getattr(card, '_origin_idol_card_id', None) or getattr(card, 'origin_idol_card_id', None))


def _is_support_unique(card: SkillCard) -> bool:
    return bool(getattr(card, '_origin_support_card_id', None) or getattr(card, 'origin_support_card_id', None))


def _is_basic_white_card(card: SkillCard) -> bool:
    name = card.name or ''
    rarity = str(card.rarity or '')
    return (
        '基本' in name
        or bool(getattr(card, 'is_initial_deck_produce_card', False))
        or rarity.endswith('_N')
        or rarity == 'N'
    )


def _is_trouble_card(card: SkillCard) -> bool:
    return 'Trouble' in str(card.category or '')


def _is_lost_card(card: SkillCard) -> bool:
    return 'Lost' in str(card.play_move_position_type or '')


def _effect_summary(card: SkillCard) -> dict[str, float]:
    out = {
        'stamina': float(card.stamina or 0),
        'review_add': 0.0,
        'review_nuke_permil': 0.0,
        'playable_add': 0.0,
        'draw_add': 0.0,
        'hit_count': 0.0,
        'enchant_count': 0.0,
    }
    for pe in card.play_effects:
        eff = pe.produce_exam_effect
        if eff is None or eff.effect_type is None:
            continue
        et = eff.effect_type
        v1 = float(eff.effect_value1 or 0)
        cnt = max(1, int(eff.effect_count or 1))
        if et == ProduceExamEffectType.ExamReview:
            out['review_add'] += v1
        elif et == ProduceExamEffectType.ExamLessonDependExamReview:
            out['review_nuke_permil'] += v1 * cnt
            out['hit_count'] += cnt
        elif et == ProduceExamEffectType.ExamPlayableValueAdd:
            out['playable_add'] += max(1.0, v1)
        elif et in (
            ProduceExamEffectType.ExamCardDraw,
            ProduceExamEffectType.ExamHandGraveCountCardDraw,
        ):
            out['draw_add'] += max(1.0, v1)
        elif et == ProduceExamEffectType.ExamStatusEnchant:
            out['enchant_count'] += 1.0
    return out


def _pitem_trigger_ids(skin_id: str) -> set[str]:
    ids: set[str] = set()
    if not skin_id:
        return ids
    for spec in get_idol_pitem_triggers(skin_id):
        ids.update(spec.target_card_ids)
    return ids


def score_card_for_enhance(card: SkillCard | None, session: Any | None) -> float:
    """Rank a candidate skill card for Targeted Enhancement (`スキルカード強化`).

    Higher score = MUST enhance first!
    Combines exact DB upgrade delta (`card+` vs `card`), idol unique & P-item trigger
    bonuses, deck tier, rarity, and hard demotion of basic white / off-archetype cards.
    """
    if card is None:
        return -50000.0
    if _is_trouble_card(card):
        return -90000.0

    skin_id = getattr(session, 'idol_card', '') or ''
    archetype = getattr(session, 'archetype', None)
    deck = getattr(session, 'deck', None)
    pitem_ids = _pitem_trigger_ids(skin_id)

    cur_val = evaluate_card_for_draft(card, archetype=archetype, skin_id=skin_id)
    upgraded = get_upgraded_card(card)
    if upgraded is not None:
        up_val = evaluate_card_for_draft(upgraded, archetype=archetype, skin_id=skin_id)
        delta_val = max(0.0, up_val - cur_val)
    else:
        up_val = cur_val
        delta_val = 0.0

    # Base value: emphasize BOTH true upgrade spike and card's post-upgrade strength
    score = delta_val * 2.2 + max(0.0, up_val) * 0.45

    # Explicit structural breakpoint bonuses comparing `card+` vs `card`
    if upgraded is not None:
        s0 = _effect_summary(card)
        s1 = _effect_summary(upgraded)
        if s1['stamina'] < s0['stamina']:
            score += (s0['stamina'] - s1['stamina']) * 2500.0
        if s1['playable_add'] > s0['playable_add']:
            score += 9000.0
        if s1['draw_add'] > s0['draw_add']:
            score += (s1['draw_add'] - s0['draw_add']) * 4000.0
        if s1['hit_count'] > s0['hit_count']:
            score += (s1['hit_count'] - s0['hit_count']) * 6000.0
        if s1['review_nuke_permil'] > s0['review_nuke_permil']:
            score += (s1['review_nuke_permil'] - s0['review_nuke_permil']) * 10.0
        if s1['review_add'] > s0['review_add']:
            score += (s1['review_add'] - s0['review_add']) * 2200.0

    # Tier 0 MUST-UPGRADE cards: Idol unique card (e.g. 自慢のお姉ちゃんだぞ 140%->180%)
    # and Idol P-item trigger card (e.g. 思い出し笑い played 3x per exam!)
    if _is_idol_unique(card):
        score += 26000.0
    if card._id in pitem_ids:
        score += 23000.0

    # Core deck tier bonus
    if deck is not None:
        tier = deck.query_priority(card)
        if tier == 0:
            score += 15000.0
        elif tier == 1:
            score += 10000.0
        elif tier == 2:
            score += 5500.0
        elif tier < 999:
            score += 2000.0

    # Rarity bonus
    rarity = str(card.rarity or '')
    if rarity.endswith('_Ssr') or rarity == 'Ssr':
        score += 5000.0
    elif rarity.endswith('_Sr') or rarity == 'Sr':
        score += 2500.0
    elif rarity.endswith('_R') or rarity == 'R':
        score += 500.0

    # Support-card unique event cards (e.g. ダメダメクッキング) are very strong upgrades
    if _is_support_unique(card):
        score += 6500.0

    # Hard demotions: NEVER waste upgrades on Basic white cards or off-archetype junk!
    if _is_basic_white_card(card):
        score -= 35000.0
    elif cur_val < 0.0 and card._id not in pitem_ids and not _is_idol_unique(card):
        score -= 25000.0

    return score


def score_card_for_removal(card: SkillCard | None, session: Any | None) -> float:
    """Rank a candidate skill card for Deletion or Change-Replacement (`削除` / `チェンジ`).

    Higher score = DELETE / REPLACE FIRST!
    Targets: Trouble > Repeatable Basic white cards > One-time Basic > Off-archetype >
    Over-duplicated > Weak R. Hard-protects Idol Unique, P-item trigger, and Core SSR/SR!
    """
    if card is None:
        return -10000.0
    if _is_trouble_card(card):
        return 120000.0

    skin_id = getattr(session, 'idol_card', '') or ''
    archetype = getattr(session, 'archetype', None)
    deck = getattr(session, 'deck', None)
    pitem_ids = _pitem_trigger_ids(skin_id)
    owned_counts = getattr(session, 'drafted_card_counts', {}) or {}
    owned = owned_counts.get(card._id, 0)

    # Hard protection for irreplaceable core pieces
    if _is_idol_unique(card):
        return -120000.0
    if card._id in pitem_ids and owned <= 2:
        return -110000.0

    # Basic N white cards: #1 compression target!
    if _is_basic_white_card(card):
        base = 92000.0 if not _is_lost_card(card) else 72000.0
        # Prefer deleting un-upgraded basics over upgraded basics
        if int(card.upgrade_count or 0) == 0:
            base += 3000.0
        # Slightly prefer deleting pure flat-score/off-archetype basics first
        draft_val = evaluate_card_for_draft(card, archetype=archetype, skin_id=skin_id)
        base -= max(0.0, draft_val) * 0.2
        return base

    draft_val = evaluate_card_for_draft(card, archetype=archetype, skin_id=skin_id)
    tier = deck.query_priority(card) if deck is not None else 999

    # Off-archetype pollution cards (e.g. pure Genki/Aggressive in Good Impression)
    if draft_val < -5000.0 and tier >= 999:
        return 58000.0 - draft_val * 0.25

    # Protect core deck cards unless heavily over-duplicated
    if tier <= 1 and owned <= 2:
        return -80000.0 - draft_val * 0.2

    # Over-duplicated regular card (3+ copies)
    if owned >= 3:
        return 26000.0 - draft_val * 0.1

    # Otherwise prefer removing the lowest-value non-core card
    score = 12000.0 - draft_val * 0.5
    if _is_lost_card(card):
        # One-time Lost cards self-compress, so keep them over repeatable weak cards
        score -= 6000.0
    rarity = str(card.rarity or '')
    if rarity.endswith('_Ssr') or rarity == 'Ssr':
        score -= 25000.0
    elif rarity.endswith('_Sr') or rarity == 'Sr':
        score -= 10000.0
    return score


def score_card_for_change_pick(card: SkillCard | None, session: Any | None) -> tuple[int, float]:
    """Rank a candidate NEW card in Skill Card Change Stage 1 (lower key = better!)."""
    if card is None:
        return (9999, 0.0)
    skin_id = getattr(session, 'idol_card', '') or ''
    archetype = getattr(session, 'archetype', None)
    deck = getattr(session, 'deck', None)
    pitem_ids = _pitem_trigger_ids(skin_id)
    is_pitem = card._id in pitem_ids

    if is_pitem:
        base_tier = -1
    elif deck is not None:
        base_tier = deck.query_priority(card)
    else:
        base_tier = 999
    base_score = evaluate_card_for_draft(card, archetype=archetype, skin_id=skin_id)
    if session is not None and hasattr(session, 'adjust_draft_priority'):
        adj_tier, adj_score = session.adjust_draft_priority(
            card,
            base_tier=base_tier,
            base_score=base_score,
            is_pitem_trigger=is_pitem,
        )
        return (adj_tier, -adj_score)
    return (base_tier, -base_score)


def score_pitem_option_text(text: str, session: Any | None = None) -> float:
    """Score an H.I.F. / Produce P-Item or Customize option from its OCR preview text.

    Calibrated directly against `ProduceCustomizeItem` & `ProduceItem` in `game.db`:
    - Guaranteed triggers (`レッスン終了時`, `以降の試験開始時`) beat conditional ones (`相談選択時`).
    - High-impact deck upgrades (`強化済みのスキルカード`, `高確率でSSR`, `選択して強化`, `選択して削除`,
      `選択してコピー`, `セレクトチェンジ`) beat flat P-point / discount effects.
    - Archetype & Idol stat priority alignment (`好印象` / `ダンス` / `ビジュアル` for Kotone).
    """
    if not text:
        return 0.0
    t = text.replace(' ', '').replace('\n', '')
    score = 0.0

    # 1. Trigger reliability
    if 'レッスン終了時' in t:
        score += 50.0
    elif '以降の試験開始時' in t or '試験開始時' in t or 'オーディション' in t:
        score += 42.0
    elif 'ターン開始' in t or '使用するごとに' in t or '使用後' in t:
        score += 40.0
    elif 'おでかけ終了時' in t or '差し入れ終了時' in t:
        score += 22.0
    elif '相談選択時' in t:
        score += 12.0

    if '以降の試験開始時' in t:
        score += 24.0  # permanent across remaining exams vs single next exam

    # 2. High-impact deck/card customize rewards
    if '強化済みのスキルカード' in t:
        score += 58.0
    if '高確率でSSR' in t or 'SSR' in t:
        score += 42.0
    if '選択して強化' in t:
        score += 48.0
    if '選択して削除' in t:
        score += 44.0
    if '選択してコピー' in t:
        score += 40.0
    if 'セレクトチェンジ' in t:
        score += 34.0
    if 'ランダムなスキルカードを強化' in t:
        score += 24.0

    # 3. Battle action / draw / multiplier / drink / sustain keywords
    if 'スキルカード使用数追加' in t:
        score += 55.0
    if 'スキルカードを' in t and '引く' in t:
        score += 35.0
    if 'パラメータ上昇量増加' in t or 'スコア倍率' in t:
        score += 38.0
    if 'Pドリンクを選択して獲得' in t:
        score += 30.0
    elif 'Pドリンク' in t:
        score += 18.0
    if '消費体力削減' in t:
        score += 25.0

    # HP sustain scaling (e.g. 体力回復12 > 体力回復6)
    m_hp = re.search(r'体力回復(\d+)', t)
    if m_hp:
        score += min(45.0, int(m_hp.group(1)) * 3.0)

    # P-point scaling (e.g. Pポイント+60)
    m_pp = re.search(r'Pポイント\+?(\d+)', t)
    if m_pp:
        score += min(28.0, int(m_pp.group(1)) * 0.35)

    if '割引' in t:
        score += 8.0

    # 4. Archetype alignment
    archetype = getattr(session, 'archetype', None)
    arch_name = archetype.name if archetype is not None else ''
    archetype_keywords: dict[str, tuple[str, ...]] = {
        'ExamReview': ('好印象', '好印象強化', '好印象増加'),
        'ExamCardPlayAggressive': ('やる気', '元気'),
        'ExamParameterBuff': ('好調', '絶好調'),
        'ExamLessonBuff': ('集中',),
        'ExamConcentration': ('強気', '指針'),
        'ExamPreservation': ('温存', '強気'),
        'ExamFullPower': ('全力',),
        'ExamFullPowerPoint': ('全力',),
    }
    if arch_name in archetype_keywords:
        for kw in archetype_keywords[arch_name]:
            if kw in t:
                score += 22.0
                # Parse stack number (e.g. 好印象+6 > 好印象+2)
                m_val = re.search(rf'{kw}\+?(\d+)', t)
                if m_val:
                    score += min(30.0, int(m_val.group(1)) * 4.5)

    # 5. Idol primary/secondary stat alignment (e.g. ダンス > ビジュアル > ボーカル for Kotone)
    skin_id = getattr(session, 'idol_card', None)
    stat_order = get_idol_stat_priority(skin_id)
    stat_jp = {'vocal': 'ボーカル', 'dance': 'ダンス', 'visual': 'ビジュアル'}
    stat_weights = {stat_order[0]: 24.0, stat_order[1]: 14.0, stat_order[2]: 3.0}
    for st, jp in stat_jp.items():
        if jp in t:
            score += stat_weights[st]

    return score
