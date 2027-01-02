"""Data-driven battle evaluation lookup backed by Bandai's official game.db tables.

Loads and caches:
- ``ProduceExamAutoEvaluation`` (archetype × remaining-turn effect weights)
- ``ProduceExamAutoPlayProduceCardEvaluation`` / ``ProduceExamAutoPlayCardEvaluation``
  (per-card turn timing overrides)
- ``ProduceExamAutoGrowEffectEvaluation`` + ``ProduceCardGrowEffect``
- ``ProduceExamStatusEnchant`` + ``ProduceExamTrigger`` (nested persistent effects)
- ``IdolCard`` -> ``ProduceItem`` -> ``ProduceItemEffect`` (idol P-item card triggers)
- ``ProduceDrink`` -> ``ProduceDrinkEffect`` (in-battle drink effect metadata)
"""

from dataclasses import dataclass
from functools import lru_cache
import logging
from typing import Literal

from ._util import parse_id_list, parse_json_list, register_cache_clear, row_dict
from .constants import ProduceExamEffectType
from .idol_card import IdolCard
from .skill_card import PRODUCE_EXAM_EFFECT_COLUMNS, ProduceExamEffect, ProduceExamEffectRow
from .sqlite import select_many

logger = logging.getLogger(__name__)

DEFAULT_ARCHETYPE_BY_PLAN: dict[str, ProduceExamEffectType] = {
    'ProducePlanType_Plan1': ProduceExamEffectType.ExamParameterBuff,
    'ProducePlanType_Plan2': ProduceExamEffectType.ExamReview,
    'ProducePlanType_Plan3': ProduceExamEffectType.ExamConcentration,
}

_EVAL_PREFIX = 'ProduceExamAutoEvaluationType_'


@dataclass(frozen=True)
class StatusEnchantSpec:
    id: str
    trigger_id: str
    trigger_phases: tuple[str, ...]
    remaining_turn_limit: int | None
    effect_ids: tuple[str, ...]


@dataclass(frozen=True)
class GrowEffectSpec:
    id: str
    effect_type: str
    value: int


@dataclass(frozen=True)
class IdolPItemTriggerSpec:
    item_id: str
    item_name: str
    target_card_ids: frozenset[str]
    target_categories: frozenset[str]
    target_effect_type: str | None
    effect_ids: tuple[str, ...]
    max_count: int


def _clamp_term(remaining_turns: int) -> int:
    if remaining_turns <= 1:
        return 1
    if remaining_turns >= 7:
        return 7
    return int(remaining_turns)


def resolve_archetype(
    skin_id: str | None,
    plan_type: str | None = None,
) -> ProduceExamEffectType:
    """Resolve the active produce exam archetype from idol skin_id or plan_type."""
    if skin_id:
        try:
            ic = IdolCard.from_skin_id(skin_id)
            if ic is not None and ic.exam_effect_type is not None:
                return ic.exam_effect_type
        except Exception:
            logger.debug('Failed to resolve idol archetype for %s.', skin_id, exc_info=True)
    if plan_type and plan_type in DEFAULT_ARCHETYPE_BY_PLAN:
        return DEFAULT_ARCHETYPE_BY_PLAN[plan_type]
    return ProduceExamEffectType.ExamParameterBuff


@lru_cache(maxsize=1)
def _auto_eval_map() -> dict[tuple[str, int, str], tuple[int, int]]:
    result: dict[tuple[str, int, str], tuple[int, int]] = {}
    try:
        rows = select_many(
            'SELECT type, examEffectType, remainingTerm, evaluationType, evaluation, '
            'examStatusEnchantCoefficientPermil '
            'FROM ProduceExamAutoEvaluation '
            "WHERE type IN ('ExamPlayType_ManualPlayAudition', 'ExamPlayType_AutoPlay')"
        )
    except Exception:
        logger.debug('ProduceExamAutoEvaluation query failed.', exc_info=True)
        return result

    # Load ManualPlayAudition first, then overlay AutoPlay (which has fuller buff weights).
    for play_type in ('ExamPlayType_ManualPlayAudition', 'ExamPlayType_AutoPlay'):
        for r in rows:
            if r['type'] != play_type:
                continue
            key = (str(r['examEffectType']), int(r['remainingTerm']), str(r['evaluationType']))
            ev = int(r['evaluation'] or 0)
            permil = int(r['examStatusEnchantCoefficientPermil'] or 0)
            if play_type == 'ExamPlayType_AutoPlay' or key not in result:
                # Preserve significant ManualPlayAudition value if AutoPlay has placeholder 0/1
                prev = result.get(key)
                if prev is not None and abs(ev) <= 1 and abs(prev[0]) > 1:
                    continue
                result[key] = (ev, permil)
    return result


@lru_cache(maxsize=1)
def _card_override_map() -> dict[tuple[str, int], int]:
    result: dict[tuple[str, int], int] = {}
    try:
        for r in select_many(
            'SELECT produceCardId, remainingTerm, evaluation '
            'FROM ProduceExamAutoPlayCardEvaluation '
            'WHERE evaluation != 0'
        ):
            result[(str(r['produceCardId']), int(r['remainingTerm']))] = int(r['evaluation'])
    except Exception:
        logger.debug('ProduceExamAutoPlayCardEvaluation query failed.', exc_info=True)

    try:
        for r in select_many(
            'SELECT produceCardId, remainingTerm, evaluation '
            'FROM ProduceExamAutoPlayProduceCardEvaluation '
            "WHERE type = 'ExamPlayType_AutoPlay' AND evaluation != 0"
        ):
            result[(str(r['produceCardId']), int(r['remainingTerm']))] = int(r['evaluation'])
    except Exception:
        logger.debug('ProduceExamAutoPlayProduceCardEvaluation query failed.', exc_info=True)
    return result


@lru_cache(maxsize=1)
def _grow_effect_map() -> dict[str, GrowEffectSpec]:
    result: dict[str, GrowEffectSpec] = {}
    try:
        for r in select_many('SELECT id, effectType, value FROM ProduceCardGrowEffect'):
            gid = str(r['id'])
            result[gid] = GrowEffectSpec(
                id=gid,
                effect_type=str(r['effectType'] or ''),
                value=int(r['value'] or 0),
            )
    except Exception:
        logger.debug('ProduceCardGrowEffect query failed.', exc_info=True)
    return result


@lru_cache(maxsize=1)
def _grow_eval_map() -> dict[tuple[str, int, str], int]:
    result: dict[tuple[str, int, str], int] = {}
    try:
        for r in select_many(
            'SELECT examEffectType, remainingTerm, growEffectType, evaluation '
            'FROM ProduceExamAutoGrowEffectEvaluation '
            "WHERE type = 'ExamPlayType_AutoPlay'"
        ):
            key = (str(r['examEffectType']), int(r['remainingTerm']), str(r['growEffectType']))
            result[key] = int(r['evaluation'] or 0)
    except Exception:
        logger.debug('ProduceExamAutoGrowEffectEvaluation query failed.', exc_info=True)
    return result


@lru_cache(maxsize=1)
def _exam_effect_map() -> dict[str, ProduceExamEffect]:
    result: dict[str, ProduceExamEffect] = {}
    try:
        rows = select_many(f'SELECT {PRODUCE_EXAM_EFFECT_COLUMNS} FROM ProduceExamEffect')
        for r in rows:
            parsed = ProduceExamEffectRow.model_validate(row_dict(r))
            result[parsed.id] = ProduceExamEffect.from_row(parsed)
    except Exception:
        logger.debug('ProduceExamEffect cache load failed.', exc_info=True)
    return result


@lru_cache(maxsize=1)
def _trigger_meta_map() -> dict[str, tuple[tuple[str, ...], int | None, str | None]]:
    """Map trigger_id -> (phase_types, remaining_turn_limit, produce_card_search_id)."""
    result: dict[str, tuple[tuple[str, ...], int | None, str | None]] = {}
    try:
        rows = select_many(
            'SELECT id, phaseTypes, fieldStatusTypes, fieldStatusValues, produceCardSearchId '
            'FROM ProduceExamTrigger'
        )
        for r in rows:
            tid = str(r['id'])
            phases = tuple(str(x) for x in parse_json_list(r['phaseTypes']))
            f_types = [str(x) for x in parse_json_list(r['fieldStatusTypes'])]
            f_vals = parse_json_list(r['fieldStatusValues'])
            rem_limit: int | None = None
            for idx, ft in enumerate(f_types):
                if ft == 'ProduceExamFieldStatusType_RemainingTurn' and idx < len(f_vals):
                    try:
                        rem_limit = int(f_vals[idx])
                    except (TypeError, ValueError):
                        pass
            search_id = str(r['produceCardSearchId'] or '') or None
            result[tid] = (phases, rem_limit, search_id)
    except Exception:
        logger.debug('ProduceExamTrigger cache load failed.', exc_info=True)
    return result


@lru_cache(maxsize=1)
def _status_enchant_map() -> dict[str, StatusEnchantSpec]:
    triggers = _trigger_meta_map()
    result: dict[str, StatusEnchantSpec] = {}
    try:
        rows = select_many(
            'SELECT id, produceExamTriggerId, produceExamEffectIds FROM ProduceExamStatusEnchant'
        )
        for r in rows:
            eid = str(r['id'])
            tid = str(r['produceExamTriggerId'] or '')
            phases, rem_limit, _ = triggers.get(tid, ((), None, None))
            effect_ids = tuple(parse_id_list(r['produceExamEffectIds']))
            result[eid] = StatusEnchantSpec(
                id=eid,
                trigger_id=tid,
                trigger_phases=phases,
                remaining_turn_limit=rem_limit,
                effect_ids=effect_ids,
            )
    except Exception:
        logger.debug('ProduceExamStatusEnchant cache load failed.', exc_info=True)
    return result


@lru_cache(maxsize=1)
def _card_category_map() -> dict[str, str]:
    result: dict[str, str] = {}
    try:
        for r in select_many(
            'SELECT DISTINCT id, category FROM ProduceCard WHERE upgradeCount = 0'
        ):
            if r['category']:
                result[str(r['id'])] = str(r['category'])
    except Exception:
        logger.debug('ProduceCard category cache load failed.', exc_info=True)
    return result


@lru_cache(maxsize=1)
def _card_search_map() -> dict[str, tuple[frozenset[str], frozenset[str], str | None]]:
    result: dict[str, tuple[frozenset[str], frozenset[str], str | None]] = {}
    try:
        for r in select_many(
            'SELECT id, produceCardIds, cardCategories, examEffectType FROM ProduceCardSearch'
        ):
            sid = str(r['id'])
            cids = frozenset(parse_id_list(r['produceCardIds']))
            cats = frozenset(str(x) for x in parse_json_list(r['cardCategories']) if x)
            etype = str(r['examEffectType'] or '')
            if not etype or etype.endswith('_Unknown'):
                etype = None
            result[sid] = (cids, cats, etype)
    except Exception:
        logger.debug('ProduceCardSearch cache load failed.', exc_info=True)
    return result


@lru_cache(maxsize=64)
def get_idol_pitem_triggers(skin_id: str) -> tuple[IdolPItemTriggerSpec, ...]:
    """Return all CardPlay P-item triggers owned by the idol identified by skin_id."""
    if not skin_id:
        return ()
    try:
        rows = select_many(
            'SELECT IC.beforeProduceItemId, IC.afterProduceItemId '
            'FROM IdolCard IC '
            'JOIN IdolCardSkin ICS ON IC.id = ICS.idolCardId '
            'WHERE ICS.id = ?',
            skin_id,
        )
    except Exception:
        logger.debug('Idol P-item query failed for %s.', skin_id, exc_info=True)
        return ()
    if not rows:
        return ()

    item_id = str(rows[0]['afterProduceItemId'] or rows[0]['beforeProduceItemId'] or '')
    if not item_id:
        return ()

    try:
        item_rows = select_many(
            'SELECT id, name, produceItemEffectIds FROM ProduceItem WHERE id = ?',
            item_id,
        )
    except Exception:
        return ()
    if not item_rows:
        return ()

    item_name = str(item_rows[0]['name'] or item_id)
    ie_ids = parse_id_list(item_rows[0]['produceItemEffectIds'])
    if not ie_ids:
        return ()

    triggers = _trigger_meta_map()
    enchants = _status_enchant_map()
    searches = _card_search_map()
    specs: list[IdolPItemTriggerSpec] = []

    for ie_id in ie_ids:
        ie_rows = select_many(
            'SELECT effectType, effectCount, produceExamStatusEnchantId '
            'FROM ProduceItemEffect WHERE id = ?',
            ie_id,
        )
        if not ie_rows:
            continue
        ie = ie_rows[0]
        enchant_id = str(ie['produceExamStatusEnchantId'] or '')
        if not enchant_id or enchant_id not in enchants:
            continue
        enc = enchants[enchant_id]
        phases, _, search_id = triggers.get(enc.trigger_id, ((), None, None))
        if not any(
            p in ('ProduceExamPhaseType_ExamCardPlay', 'ProduceExamPhaseType_ExamCardPlayAfter')
            for p in phases
        ):
            continue
        cids: frozenset[str] = frozenset()
        cats: frozenset[str] = frozenset()
        etype: str | None = None
        if search_id and search_id in searches:
            cids, cats, etype = searches[search_id]
        # Only expose concrete triggers (card_id, category, or effect_type)
        if not cids and not cats and not etype:
            continue
        max_count = int(ie['effectCount'] or 0)
        specs.append(
            IdolPItemTriggerSpec(
                item_id=item_id,
                item_name=item_name,
                target_card_ids=cids,
                target_categories=cats,
                target_effect_type=etype,
                effect_ids=enc.effect_ids,
                max_count=max_count,
            )
        )
    return tuple(specs)


@lru_cache(maxsize=1)
def _drink_effects_map() -> dict[str, tuple[ProduceExamEffect, ...]]:
    effects = _exam_effect_map()
    drink_effect_link: dict[str, str] = {}
    try:
        for r in select_many('SELECT id, produceExamEffectId FROM ProduceDrinkEffect'):
            if r['produceExamEffectId']:
                drink_effect_link[str(r['id'])] = str(r['produceExamEffectId'])
    except Exception:
        logger.debug('ProduceDrinkEffect cache load failed.', exc_info=True)
        return {}

    result: dict[str, tuple[ProduceExamEffect, ...]] = {}
    try:
        for r in select_many('SELECT id, produceDrinkEffectIds FROM ProduceDrink'):
            did = str(r['id'])
            de_ids = parse_id_list(r['produceDrinkEffectIds'])
            resolved = []
            for de_id in de_ids:
                ee_id = drink_effect_link.get(de_id)
                if ee_id and ee_id in effects:
                    resolved.append(effects[ee_id])
            result[did] = tuple(resolved)
    except Exception:
        logger.debug('ProduceDrink cache load failed.', exc_info=True)
    return result


def auto_eval_weight(
    archetype: ProduceExamEffectType,
    remaining_turns: int,
    evaluation_type: str,
) -> tuple[int, int]:
    """Return Bandai's ``(evaluation, examStatusEnchantCoefficientPermil)`` weight."""
    full_eval = (
        evaluation_type
        if evaluation_type.startswith(_EVAL_PREFIX)
        else _EVAL_PREFIX + evaluation_type
    )
    return _auto_eval_map().get((archetype.value, _clamp_term(remaining_turns), full_eval), (0, 0))


def card_turn_override(card_id: str, remaining_turns: int) -> int:
    """Return Bandai's per-card per-turn priority override (``+1000000``, ``-100000``, or ``0``)."""
    return _card_override_map().get((card_id, _clamp_term(remaining_turns)), 0)


def grow_effect_evaluation(
    archetype: ProduceExamEffectType,
    remaining_turns: int,
    grow_effect_id: str,
) -> float:
    """Evaluate a single ``ProduceCardGrowEffect`` ID for the archetype and remaining turns."""
    spec = _grow_effect_map().get(grow_effect_id)
    if spec is None:
        return 0.0
    ev = _grow_eval_map().get((archetype.value, _clamp_term(remaining_turns), spec.effect_type), 0)
    if abs(ev) <= 1:
        # Fallback for grow effect types with placeholder weights in game.db
        et = spec.effect_type
        val = max(1, abs(spec.value))
        if 'LessonAdd' in et or 'LessonCountAdd' in et:
            return val * (150.0 if remaining_turns >= 4 else 60.0)
        if 'ReviewAdd' in et:
            return val * (1800.0 if archetype == ProduceExamEffectType.ExamReview else 150.0)
        if 'AggressiveAdd' in et:
            return val * (1800.0 if archetype == ProduceExamEffectType.ExamCardPlayAggressive else 150.0)
        if 'LessonBuffAdd' in et or 'ParameterBuff' in et:
            return val * (1500.0 if archetype in (ProduceExamEffectType.ExamLessonBuff, ProduceExamEffectType.ExamParameterBuff) else 150.0)
        if 'FullPowerPointAdd' in et:
            return val * (1600.0 if archetype in (ProduceExamEffectType.ExamFullPower, ProduceExamEffectType.ExamConcentration) else 100.0)
        if 'CostReduce' in et:
            return val * 600.0
        if 'CostAdd' in et:
            return -val * 150.0
        return 0.0
    return float(ev) * max(1, abs(spec.value))


def get_exam_effect(effect_id: str) -> ProduceExamEffect | None:
    return _exam_effect_map().get(effect_id)


def resolve_chained_effect(effect: ProduceExamEffect) -> ProduceExamEffect | None:
    """Resolve the inner effect of a timer or chained ``ProduceExamEffect``."""
    effects = _exam_effect_map()
    if effect._chain_produce_exam_effect_id:
        chained = effects.get(effect._chain_produce_exam_effect_id)
        if chained is not None:
            return chained
    # ExamEffectTimerEndTurn embeds target effect id after a second 'e_effect-' token
    marker = '-e_effect-'
    idx = effect._id.find(marker)
    if idx >= 0:
        embedded_id = effect._id[idx + 1:]
        return effects.get(embedded_id)
    return None


def get_status_enchant(enchant_id: str) -> StatusEnchantSpec | None:
    return _status_enchant_map().get(enchant_id)


def get_card_category(card_id: str) -> str | None:
    return _card_category_map().get(card_id)


def get_drink_effects(drink_id: str) -> tuple[ProduceExamEffect, ...]:
    return _drink_effects_map().get(drink_id, ())


@lru_cache(maxsize=64)
def get_idol_stat_priority(
    skin_id: str | None,
) -> tuple[Literal['vocal', 'dance', 'visual'], Literal['vocal', 'dance', 'visual'], Literal['vocal', 'dance', 'visual']]:
    """Return ('vocal'|'dance'|'visual') ordered highest-to-lowest by IdolCard growth rate."""
    default: tuple[Literal['vocal', 'dance', 'visual'], Literal['vocal', 'dance', 'visual'], Literal['vocal', 'dance', 'visual']] = (
        'dance',
        'visual',
        'vocal',
    )
    if not skin_id:
        return default
    try:
        rows = select_many(
            'SELECT IC.produceVocalGrowthRatePermil, IC.produceDanceGrowthRatePermil, '
            'IC.produceVisualGrowthRatePermil, IC.produceVocal, IC.produceDance, IC.produceVisual '
            'FROM IdolCard IC '
            'JOIN IdolCardSkin ICS ON IC.id = ICS.idolCardId '
            'WHERE ICS.id = ?',
            skin_id,
        )
    except Exception:
        return default
    if not rows:
        return default
    r = rows[0]
    scored: list[tuple[tuple[int, int], Literal['vocal', 'dance', 'visual']]] = [
        ((int(r['produceVocalGrowthRatePermil'] or 0), int(r['produceVocal'] or 0)), 'vocal'),
        ((int(r['produceDanceGrowthRatePermil'] or 0), int(r['produceDance'] or 0)), 'dance'),
        ((int(r['produceVisualGrowthRatePermil'] or 0), int(r['produceVisual'] or 0)), 'visual'),
    ]
    scored.sort(key=lambda item: item[0], reverse=True)
    return (scored[0][1], scored[1][1], scored[2][1])


def clear_auto_eval_caches() -> None:
    _auto_eval_map.cache_clear()
    _card_override_map.cache_clear()
    _grow_effect_map.cache_clear()
    _grow_eval_map.cache_clear()
    _exam_effect_map.cache_clear()
    _trigger_meta_map.cache_clear()
    _status_enchant_map.cache_clear()
    _card_category_map.cache_clear()
    _card_search_map.cache_clear()
    get_idol_pitem_triggers.cache_clear()
    get_idol_stat_priority.cache_clear()
    _drink_effects_map.cache_clear()


register_cache_clear(clear_auto_eval_caches)
