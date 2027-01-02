from typing_extensions import override, assert_never

from kotonebot import logging

from .ui import CardGameObject
from .page import LessonBattleContext
from .strategy import AbstractBattleStrategy
from kaa.db.constants import ProduceExamEffectType

logger = logging.getLogger(__name__)

def _default(val: int | None, default: int) -> int:
    return val if val is not None else default

class ExpertSystemStrategy(AbstractBattleStrategy):
    @override
    def on_action(self, ctx: 'LessonBattleContext') -> bool:
        hands = ctx.fetch_hands()
        if not hands:
            return False
        playable = [h for h in hands if h is not None and h.available and h.card is not None]
        if not playable:
            logger.info('No playable cards available, fallback to recommended card detection.')
            return False
        best_card = max(playable, key=lambda card: self._evaluate_card(ctx, card))
        logger.info('Best card: %s', best_card)
        ctx.commit(best_card)
        return True

    def _evaluate_card(self, ctx: 'LessonBattleContext', card: CardGameObject) -> float:
        if not card.card:
            logger.warning('Unrecognized card encountered in expert strategy. %s', card)
            return -9999.0  # 极低分，避免使用未识别的卡片
        
        # ====== 评估消费 ======
        score_cost: float = 0
        card2 = card.card
        # 4点费用以下不扣分，4点费用以上扣（费用-4）分
        # 体力越少，消耗惩罚越大
        if _default(card2.stamina, 0) > 0: # 扣元气
            ratio = _default(ctx.fetch_stamina(), 20) / 20
            weight = 1
        else: # 扣体力
            ratio = _default(ctx.fetch_hp(), 20) / 20
            weight = 2.0 if ratio < 0.3 else 1.0

        cost = card2.stamina or card2.force_stamina or 0
        if cost <= 4:
            score_cost = 0.0  # 4点及以下费用不扣分
        else:
            # 扣分 = -(费用 - 4) * 权重
            score_cost = -(cost - 4) * weight


        # ====== 评估 buff ======
        effects = card.card.play_effects
        score_effects: float = 0.0
        # 稀有度与固有卡加权：避免基础白卡盖过偶像专属 SSR / 高稀有核心卡
        card_id_str = getattr(card2, '_id', '') or ''
        card_rarity = getattr(card2, 'rarity', '') or ''
        if '-ido-' in card_id_str:
            score_effects += 350.0
        elif card_rarity == 'ProduceCardRarity_Ssr':
            score_effects += 80.0
        elif card_rarity == 'ProduceCardRarity_Sr':
            score_effects += 30.0
        elif getattr(card2, 'is_initial', False) or card_rarity == 'ProduceCardRarity_Normal':
            score_effects -= 50.0
        multiplier: float = 1.0 # 分数倍率，不同 buff 在不同阶段权重不同
        stamina = _default(ctx.fetch_stamina(), 20)
        remaining_turns = _default(ctx.fetch_remaining_turns(), 10)
        low_stamina = (stamina / 20) < 0.3
        late_stage = remaining_turns <= 3  # 回合后期（最后3回合集中输出）
        early_stage = remaining_turns >= 6  # 回合前期（优先叠buff/元气）
        logger.debug(
            'Info: stamina=%.2f, remaining_turns=%d,'
            'stage_type=%s',
            stamina,
            remaining_turns,
            late_stage if late_stage else early_stage,
        )

        for effect in effects:
            produce_effect = effect.produce_exam_effect
            if not produce_effect or not produce_effect.effect_type:
                continue
            
            effect_type = produce_effect.effect_type
            value1 = _default(produce_effect.effect_value1, 0)
            turn = _default(produce_effect.effect_turn, 0)

            match effect_type:
                case ProduceExamEffectType.ExamLesson:
                    score_effects += value1
                    if late_stage:
                        multiplier += 0.15
                case ProduceExamEffectType.ExamBlock:
                    score_effects += value1 * 2
                    if low_stamina:
                        multiplier += 0.2
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamPlayableValueAdd:
                    # 技能卡使用次数追加
                    score_effects += 1000.0
                case ProduceExamEffectType.ExamCardDraw:
                    score_effects += 50.0
                case ProduceExamEffectType.ExamCardUpgrade:
                    score_effects += 20.0
                case ProduceExamEffectType.ExamAntiDebuff:
                    score_effects += 20.0
                case ProduceExamEffectType.ExamDebuffRecover:
                    score_effects += 100.0
                case ProduceExamEffectType.ExamEffectTimer:
                    score_effects += 300.0
                    if early_stage:
                        multiplier += 0.25
                case ProduceExamEffectType.ExamExtraTurn:
                    # 回合追加
                    score_effects += 1000.0
                case ProduceExamEffectType.ExamHandGraveCountCardDraw:
                    score_effects += 1000.0
                case ProduceExamEffectType.ExamLessonValueMultiple:
                    score_effects += 1000.0
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamSearchPlayCardStaminaConsumptionChange:
                    score_effects += 100.0
                case ProduceExamEffectType.ExamStatusEnchant:
                    score_effects += 100.0
                case ProduceExamEffectType.ExamStatusEnchantEncore:
                    # 再演：课程结束前满足条件时自动免费再使用自身（最多 effect_count 次）。
                    # 每次再演 ≈ 0.3 次"额外出牌（1000 分）"，折损掉触发条件的不确定性。
                    cast_count = _default(produce_effect.effect_count, 1)
                    score_effects += cast_count * 300.0
                    if early_stage:
                        # 尽早打出，扩大再演的触发窗口（多数触发为每回合一次）。
                        multiplier += 0.1
                case ProduceExamEffectType.ExamAddGrowEffect:
                    score_effects += 100.0
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamCardCreateSearch:
                    score_effects += 100.0
                case ProduceExamEffectType.ExamCardSearchEffectPlayCountBuff:
                    score_effects += 1000.0
                case ProduceExamEffectType.ExamBlockRestriction:
                    score_effects += 0.0
                case ProduceExamEffectType.ExamLessonBuff:
                    # 集中
                    score_effects += value1 * 2
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamLessonAddMultipleLessonBuff:
                    # 集中翻倍
                    score_effects += 1000.0
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamParameterBuff:
                    # 好调
                    score_effects += turn * 4
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamParameterBuffMultiplePerTurn:
                    # 绝好调
                    score_effects += turn * 10
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamLessonDependParameterBuff:
                    score_effects += 100.0
                    if late_stage:
                        multiplier += 0.15
                case ProduceExamEffectType.ExamMultipleLessonBuffLesson:
                    score_effects += 200.0
                    if late_stage:
                        multiplier += 0.15
                case ProduceExamEffectType.ExamCardPlayAggressive:
                    score_effects += value1 * 2
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamAggressiveValueMultiple:
                    score_effects += 1000.0
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamReview:
                    score_effects += value1 * 12
                    if remaining_turns >= 4:
                        multiplier += 0.35
                case ProduceExamEffectType.ExamReviewAdditive:
                    score_effects += 1000.0
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamReviewValueMultiple:
                    score_effects += 1000.0
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamBlockAddMultipleAggressive:
                    score_effects += 100.0
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamBlockPerUseCardCount:
                    score_effects += 100.0
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamLessonDependExamCardPlayAggressive:
                    score_effects += value1 / 100
                    if late_stage:
                        multiplier += 0.15
                case ProduceExamEffectType.ExamLessonDependBlock:
                    score_effects += value1 / 50
                    if late_stage:
                        multiplier += 0.15
                case ProduceExamEffectType.ExamLessonDependExamReview:
                    if remaining_turns >= 8:
                        score_effects += value1 / 200
                    elif remaining_turns <= 4:
                        score_effects += value1 / 12
                        multiplier += 0.5
                    else:
                        score_effects += value1 / 30
                case ProduceExamEffectType.ExamConcentration:
                    score_effects += 100.0
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamPreservation:
                    score_effects += 200.0
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamFullPowerPoint:
                    score_effects += value1 * 2
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamEnthusiasticAdditive:
                    score_effects += value1 * 2
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamLessonFullPowerPoint:
                    score_effects += 100.0
                    if late_stage:
                        multiplier += 0.15
                case ProduceExamEffectType.StanceLock:
                    score_effects += 0.0
                case ProduceExamEffectType.ExamLessonAddMultipleParameterBuff:
                    score_effects += 200.0
                    if late_stage:
                        multiplier += 0.15
                case ProduceExamEffectType.ExamStaminaConsumptionAdd:
                    score_effects += -10.0
                case ProduceExamEffectType.ExamStaminaConsumptionDown:
                    score_effects += turn * 2
                case ProduceExamEffectType.ExamStaminaConsumptionDownFix:
                    score_effects += value1 * 2
                case ProduceExamEffectType.ExamStaminaRecoverFix:
                    score_effects += 10.0
                    if low_stamina:
                        multiplier += 0.2
                case ProduceExamEffectType.ExamStaminaRecoverMultiple:
                    score_effects += 10.0
                    if low_stamina:
                        multiplier += 0.2
                case ProduceExamEffectType.ExamMultipleEnthusiasticLesson:
                    # パラメータ+value1（熱意効果を2倍適用），例：手を伸ばした先に (p_card-03-ido-3_197, value1=1)
                    # 基础分按 ExamLesson 计，热意翻倍协同按 ExamMultipleLessonBuffLesson 同档给 bonus
                    score_effects += value1 + 200.0
                    if late_stage:
                        multiplier += 0.15
                case ProduceExamEffectType.ExamLessonDependStamina:
                    # 参数依赖体力值，例：自然体の魅力 (p_card-01-ido-3_213)，value1=10000 代表体力值的 1000%
                    # 与 ExamLessonDependBlock (value1/50) 同口径：10000/50=200，与集中强化档相当
                    score_effects += value1 / 50
                    if late_stage:
                        multiplier += 0.15
                case ProduceExamEffectType.ExamFullPowerLessonMultipleAdditive:
                    # 全力強化（全力效果倍率加成），value1=200 代表 +20%，多为永久 buff
                    # 参考 ExamLessonValueMultiple / ExamAggressiveValueMultiple（倍率 setup≈1000，早打早收益）
                    score_effects += 1000.0
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamReviewCountAdd:
                    # 好印象追加発動次数，无引用卡牌
                    # 参考 ExamReviewAdditive / ExamPlayableValueAdd（额外行动≈1000，早打早收益）
                    score_effects += 1000.0
                    if early_stage:
                        multiplier += 0.1
                case ProduceExamEffectType.ExamAggressiveAdditiveFix | ProduceExamEffectType.ExamBlockDependBlockConsumptionSum | ProduceExamEffectType.ExamForcePlayCardSearchWithCost | ProduceExamEffectType.ExamLessonBuffAdditiveFix | ProduceExamEffectType.ExamLessonBuffPerSearchCount | ProduceExamEffectType.ExamLessonDependBlockAndSearchCount | ProduceExamEffectType.ExamLessonDependBlockConsumptionSum | ProduceExamEffectType.ExamParameterBuffMultiplePerTurnReduce:
                    # 增量 buff 系（参考 ExamLessonBuffAdditive=0，如 わたしを支える言葉/あなたがくれた夢）
                    # 检索条件系（参考 ExamLessonPerSearchCount/ExamReviewPerSearchCount=0）
                    # 消耗累计系（参考 ExamLessonDependPlayCardCountSum=0，如 輝きの到達点）
                    # 自身减益系（参考 ExamParameterBuffReduce=0）及无引用卡牌，暂计 0 分避免误导排序
                    score_effects += 0.0
                case ProduceExamEffectType.ExamAggressiveAdditive | ProduceExamEffectType.ExamAggressiveReduce | ProduceExamEffectType.ExamBlockAddDown | ProduceExamEffectType.ExamBlockDependExamReview | ProduceExamEffectType.ExamBlockDown | ProduceExamEffectType.ExamBlockFix | ProduceExamEffectType.ExamBlockValueMultiple | ProduceExamEffectType.ExamCardCreateId | ProduceExamEffectType.ExamCardDuplicate | ProduceExamEffectType.ExamCardMove | ProduceExamEffectType.ExamEnthusiasticMultiple | ProduceExamEffectType.ExamForcePlayCardSearch | ProduceExamEffectType.ExamFullPower | ProduceExamEffectType.ExamFullPowerPointAdditive | ProduceExamEffectType.ExamFullPowerPointReduce | ProduceExamEffectType.ExamGimmickLessonDebuff | ProduceExamEffectType.ExamGimmickParameterDebuff | ProduceExamEffectType.ExamGimmickPlayCardLimit | ProduceExamEffectType.ExamGimmickSleepy | ProduceExamEffectType.ExamGimmickSlump | ProduceExamEffectType.ExamGimmickStartTurnCardDrawDown | ProduceExamEffectType.ExamItemFireLimitAdd | ProduceExamEffectType.ExamLessonBuffAdditive | ProduceExamEffectType.ExamLessonBuffDependParameterBuff | ProduceExamEffectType.ExamLessonBuffMultiple | ProduceExamEffectType.ExamLessonBuffReduce | ProduceExamEffectType.ExamLessonDependPlayCardCountSum | ProduceExamEffectType.ExamLessonDependStaminaConsumptionSum | ProduceExamEffectType.ExamLessonFix | ProduceExamEffectType.ExamLessonPerSearchCount | ProduceExamEffectType.ExamLessonValueMultipleDependReviewOrAggressive | ProduceExamEffectType.ExamLessonValueMultipleDown | ProduceExamEffectType.ExamOverPreservation | ProduceExamEffectType.ExamPanic | ProduceExamEffectType.ExamParameterBuffAdditive | ProduceExamEffectType.ExamParameterBuffDependLessonBuff | ProduceExamEffectType.ExamParameterBuffReduce | ProduceExamEffectType.ExamReviewDependExamBlock | ProduceExamEffectType.ExamReviewDependExamCardPlayAggressive | ProduceExamEffectType.ExamReviewMultiple | ProduceExamEffectType.ExamReviewPerSearchCount | ProduceExamEffectType.ExamReviewReduce | ProduceExamEffectType.ExamStaminaConsumptionAddFix | ProduceExamEffectType.ExamStaminaDamage | ProduceExamEffectType.ExamStaminaRecoverRestriction | ProduceExamEffectType.ExamStaminaReduceFix | ProduceExamEffectType.ExamStaminaReduce | ProduceExamEffectType.ExamStanceReset:
                    score_effects += 0.0
                case _:
                    assert_never(effect_type)

        score = score_effects * multiplier + score_cost
        logger.debug('Evaluated card %s: effects_score=%.2f, cost_score=%.2f, total_score=%.2f', card.card.name, score_effects, score_cost, score)
        return score
