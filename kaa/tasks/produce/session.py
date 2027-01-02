import logging
from dataclasses import dataclass, field
from functools import cached_property

from kaa.config.const import HajimeScenario, NiaScenario, Scenario
from kaa.config.deck import CardDeck
from kaa.db.idol_card import IdolCard
from kaa.db.constants import ProduceExamEffectType, ShowExamEffectType

logger = logging.getLogger(__name__)

__all__ = [
    'HajimeScenario',
    'NiaScenario',
    'Scenario',
    'ProduceSession',
    'resolve_deck',
    'identify_idol_card',
]


@dataclass
class ProduceSession:
    idol_card: str
    """偶像卡 skin_id。"""
    scenario: Scenario
    """培育方案类型。"""
    is_resumed: bool
    """是否为继续培育。"""
    deck: CardDeck | None = None
    """该次培育使用的卡组。为空时表示无卡组（不使用优先级选卡）。"""
    drafted_card_counts: dict[str, int] = field(default_factory=dict)
    """本局培育已抓取/购买的技能卡计数（card_id -> count），用于边际递减防堆重复卡。"""
    drafted_role_counts: dict[str, int] = field(default_factory=dict)
    """本局已抓取卡牌职能计数（stacker / finisher / enchant / draw），用于防构筑失衡。"""

    _card: IdolCard | None = field(default=None, init=False, repr=False)

    @cached_property
    def archetype(self) -> ProduceExamEffectType | None:
        if self._card is None:
            self._card = IdolCard.from_skin_id(self.idol_card)
        return self._card.exam_effect_type if self._card else None

    @cached_property
    def show_archetype(self) -> ShowExamEffectType | None:
        if self._card is None:
            self._card = IdolCard.from_skin_id(self.idol_card)
        return self._card.show_exam_effect_type if self._card else None

    @staticmethod
    def classify_card_roles(card) -> set[str]:
        roles: set[str] = set()
        if card is None:
            return roles
        for pe in getattr(card, 'play_effects', ()) or ():
            eff = getattr(pe, 'produce_exam_effect', None)
            et = getattr(eff, 'effect_type', None) if eff is not None else None
            if et is None:
                continue
            if et in (
                ProduceExamEffectType.ExamReview,
                ProduceExamEffectType.ExamReviewValueMultiple,
                ProduceExamEffectType.ExamReviewAdditive,
                ProduceExamEffectType.ExamReviewMultiple,
                ProduceExamEffectType.ExamCardPlayAggressive,
                ProduceExamEffectType.ExamAggressiveValueMultiple,
                ProduceExamEffectType.ExamParameterBuff,
                ProduceExamEffectType.ExamLessonBuff,
            ):
                roles.add('stacker')
            elif et in (
                ProduceExamEffectType.ExamLessonDependExamReview,
                ProduceExamEffectType.ExamLessonDependBlock,
                ProduceExamEffectType.ExamLessonDependExamCardPlayAggressive,
                ProduceExamEffectType.ExamLessonDependParameterBuff,
            ):
                roles.add('finisher')
            elif et in (
                ProduceExamEffectType.ExamStatusEnchant,
                ProduceExamEffectType.ExamEffectTimer,
            ):
                roles.add('enchant')
            elif et in (
                ProduceExamEffectType.ExamCardDraw,
                ProduceExamEffectType.ExamHandGraveCountCardDraw,
                ProduceExamEffectType.ExamPlayableValueAdd,
            ):
                roles.add('draw')
        return roles

    def record_acquired_card(self, card) -> None:
        """记录本局新获得的技能卡（用于重复张数递减与职能均衡）。"""
        if card is None or not getattr(card, '_id', None):
            return
        cid = card._id
        self.drafted_card_counts[cid] = self.drafted_card_counts.get(cid, 0) + 1
        for r in self.classify_card_roles(card):
            self.drafted_role_counts[r] = self.drafted_role_counts.get(r, 0) + 1
        logger.info(
            'Draft tracker: acquired %s (%s) -> count=%d, roles=%s',
            card.name,
            cid,
            self.drafted_card_counts[cid],
            dict(self.drafted_role_counts),
        )

    def adjust_draft_priority(
        self,
        card,
        *,
        base_tier: int,
        base_score: float,
        is_pitem_trigger: bool = False,
    ) -> tuple[int, float]:
        """按已持有张数（边际递减）与职能均衡调整选卡 tier 与 score。"""
        if card is None:
            return base_tier, base_score
        count = self.drafted_card_counts.get(card._id, 0)
        tier = base_tier
        score = float(base_score)

        # 1. 重複不可（不可叠加的持久附魔/唯一卡）：已有 1 张后强烈降权
        if getattr(card, 'no_deck_duplication', False) and count >= 1:
            tier += 10 * count
            score -= 15000.0 * count
        # 2. 偶像 P-item 触发卡（如 思い出し笑い，每场限 3 次）：第 1 张必拿、第 2 张高优、第 3 张起明显降权
        elif is_pitem_trigger:
            if count == 0:
                tier = -1
                score += 6000.0
            elif count == 1:
                tier = 0
                score += 2000.0
            elif count == 2:
                tier = 2
                score = score * 0.55 - 4000.0
            else:
                tier = 6
                score = score * 0.20 - 16000.0
        # 3. 常规可重复卡：张数越多边际收益越低，防止卡组堆满 3~4 张同名卡
        else:
            if count == 1:
                tier += 1
                score *= 0.72
            elif count == 2:
                tier += 3
                score = score * 0.40 - 3000.0
            elif count >= 3:
                tier += 6
                score = score * 0.15 - 12000.0

        # 4. 叠层卡（stacker）与斩杀卡（finisher）比例均衡
        roles = self.classify_card_roles(card)
        n_stack = self.drafted_role_counts.get('stacker', 0)
        n_fin = self.drafted_role_counts.get('finisher', 0)
        if 'finisher' in roles and 'stacker' not in roles:
            if n_fin >= n_stack + 2:
                score -= 3500.0
            elif n_stack >= n_fin + 3:
                score += 3000.0
        elif 'stacker' in roles and 'finisher' not in roles:
            if n_stack >= n_fin + 3:
                score -= 2500.0
            elif n_fin >= n_stack + 2:
                score += 3500.0

        return tier, score


def resolve_deck(skin_id: str) -> CardDeck | None:
    """根据偶像卡 skin_id 解析出该流派的系统默认卡组。"""
    from kaa.config.deck_defaults import get_default_deck

    card = IdolCard.from_skin_id(skin_id)
    archetype = card.exam_effect_type if card else None
    if archetype is None:
        return None
    return get_default_deck(archetype)

def identify_idol_card(card_img):
    """从偶像卡截图识别 skin_id。"""
    if card_img is None:
        return None
    from kaa.game_ui.idols_overview import idols_db
    db = idols_db()
    match = db.match(card_img, 20)
    if match is None:
        logger.warning('Failed to match idol card image.')
        return None
    skin_id = match.key.rsplit('_', 1)[0]
    logger.info('Identified idol card: %s (key=%s)', skin_id, match.key)
    return skin_id
