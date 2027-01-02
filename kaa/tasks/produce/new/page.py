# pyright: reportUnusedExpression=false
import functools
from typing import Any, Callable, Literal, TypeVar, ParamSpec, cast, TYPE_CHECKING
from typing_extensions import override

import cv2
import numpy as np
from kaa.db.skill_card import SkillCard
from kaa.kaa_context import produce_session
from kotonebot.primitives import Rect
from kotonebot.core import BoundPrefab, GameObject, AnyOf, Prefab
from kotonebot.errors import UnrecoverableError
from kotonebot import logging, device, sleep, Countdown, Loop, cropped, ocr, contains

from kaa.tasks import R
from kaa.tasks.common import skip
from kaa.config.const import HajimeScenario, HifScenario, NiaScenario, ProduceAction, Scenario
from kaa.tasks.actions.loading import loading
from kaa.game_ui import CommuEventButtonUI, dialog, badge
from .consts import Drink, Scene, SceneType, SelectDrinkDialog, PerformanceMetricsVal
from kaa.tasks.produce.shared.cards import CardDetectResult, detect_recommended_card, skill_card_count
from kaa.tasks.produce.shared.common import ProduceInterrupt
from kaa.game_ui.skill_card_select import match_card_region
from kaa.tasks.produce.new.owned_cards_longshot import (
    crop_rect,
    recognize_owned_from_strips,
)
if TYPE_CHECKING:
    from .controller import ProduceController

logger = logging.getLogger(__name__)
# 三个饮料的坐标
POSTIONS = [
    Rect(157, 820, 128, 128),  # x, y, w, h
    Rect(296, 820, 128, 128),
    Rect(435, 820, 128, 128),
]  # TODO: HARD CODED
_R = TypeVar("_R")
_P = ParamSpec("_P")

PITEM_POSTIONS = [
    Rect(157, 820, 128, 128), # x, y, w, h
    Rect(296, 820, 128, 128),
    Rect(435, 820, 128, 128),
] # TODO: HARD CODED

def wait_disappear(prefab: type[Prefab[Any]], timeout_sec: float = 10.0) -> bool:
    """等待 Prefab 消失

    :param prefab: 目标 Prefab 类型
    :param timeout_sec: 超时时间，单位秒
    :return: 是否成功消失
    """
    logger.debug(f"Waiting for {prefab} to disappear...")
    cd = Countdown(sec=timeout_sec).start()
    for _ in Loop():
        if cd.expired():
            logger.warning(f'Timeout waiting for {prefab} to disappear.')
            raise TimeoutError(f'Timeout waiting for {prefab} to disappear.')
            return False
        if not prefab.exists():
            logger.debug(f"{prefab} has disappeared.")
            return True
    return False

def eval_once(func: Callable[_P, _R]) -> Callable[_P, _R]:
    """
    按第一个位置参数缓存的装饰器。

    行为说明：
    - 如果调用时存在位置参数，则仅以第一个位置参数作为缓存键，后续使用相同第一个参数的调用
      将直接返回第一次计算的结果（忽略其它参数和关键字参数）。
    - 如果调用时没有任何位置参数，则使用单一的全局缓存。
    """
    cache: dict[object, _R] = {}
    global_cached_result: _R | None = None
    global_is_cached = False

    @functools.wraps(func)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        nonlocal global_cached_result, global_is_cached

        if args:
            key = args[0]
            if key in cache:
                return cast(_R, cache[key])
            result = func(*args, **kwargs)
            cache[key] = result
            return cast(_R, result)

        if not global_is_cached:
            global_cached_result = func(*args, **kwargs)
            global_is_cached = True

        return cast(_R, global_cached_result)

    return wrapper


class _SceneCheckMixin:
    def check_scene(self) -> Scene | None:
        return (
            self._check_loading()
            or self._check_interrupt_dialogs()
            or self._check_dialogs()
            or self._check_fullscreen_dialogs()
            or self._check_action_like()
            or self._battle_scene()
        )

    def check_interrupt_scene(self) -> Scene | None:
        """仅检测可在“子循环(pump)”中处理的中断/对话框类场景。

        注意：这里刻意不包含 ACTION_SELECT / PRACTICE / EXAM 等主流程场景，
        以避免在弹窗处理的阻塞循环中误触发主状态机逻辑。
        """
        return (
            self._check_loading()
            or self._check_interrupt_dialogs()
            or self._check_dialogs()
            or self._check_fullscreen_dialogs()
        )

    def _check_loading(self) -> Scene | None:
        """判断加载场景"""
        if loading():
            return Scene(SceneType.LOADING)
        return None

    def _check_interrupt_dialogs(self) -> Scene | None:
        """判断各种中断/弹窗场景"""
        # 通关 Live 演出为横屏（1280x720），竖屏模板区域会越界，直接交由 PRODUCE_END 跳过演出
        frame = device.screenshot()
        if frame is not None and frame.shape[1] > frame.shape[0]:
            logger.debug("Scene detected: PRODUCE_END (landscape live)")
            return Scene(SceneType.PRODUCE_END)

        if R.InProduce.TextOutingStaminaMax.exists():
            logger.debug("Scene detected: OUTING_STAMINA_MAX")
            return Scene(SceneType.OUTING_STAMINA_MAX)

        # P饮料到达上限
        if R.InProduce.TextPDrinkMax.exists():
            logger.debug("Scene detected: PDRINK_MAX")
            return Scene(SceneType.PDRINK_MAX)

        # P饮料到达上限确认
        if R.InProduce.TextPDrinkMaxConfirmTitle.exists():
            logger.debug("Scene detected: PDRINK_MAX_CONFIRM")
            return Scene(SceneType.PDRINK_MAX_CONFIRM)

        # # 网络错误弹窗
        # if R.Common.TextNetworkError.exists():
        #     logger.debug("Scene detected: NETWORK_ERROR")
        #     return Scene(SceneType.NETWORK_ERROR)

        # 日期变更弹窗（每日 05:00 JST 跨日刷新：自动确认、跳登录奖励回首页并续打培育，确保过夜挂机不中断）
        if R.Daily.TextDateChangeDialog.exists():
            logger.debug("Scene detected: DATE_CHANGE")
            return Scene(SceneType.DATE_CHANGE)

        # 第一次技能卡自选引导对话框
        if R.InProduce.TextSkillCardSelectGuideDialogTitle.exists():
            dialog.yes()
            return Scene(SceneType.IDLE)

        # 培育结算
        if R.InProduce.ProduceScore.TitleText.exists():
            logger.debug("Scene detected: PRODUCE_END (score)")
            return Scene(SceneType.PRODUCE_END)

        if R.InProduce.End.ButtonGenerate.exists():
            logger.debug("Scene detected: PRODUCE_END (gen memory)")
            return Scene(SceneType.PRODUCE_END)

        # 记忆封面照片选择页（メモリーにするフォトを選んでください）
        if ocr.find(contains('メモリーにするフォト'), rect=Rect(60, 400, 600, 80)) is not None:
            logger.debug("Scene detected: PRODUCE_END (select memory cover)")
            return Scene(SceneType.PRODUCE_END)

        # H.I.F. 選抜試験结束后的「開始確認 / H.I.F本戦へ」页
        if ocr.find(contains('H.I.F本戦へ'), rect=Rect(220, 1030, 280, 90)) is not None:
            logger.debug("Scene detected: PRODUCE_END (HIF main start confirm)")
            return Scene(SceneType.PRODUCE_END)

        return None

    def _check_dialogs(self) -> Scene | None:
        # 卡片选择
        logger.verbose("Check skill card select...")
        if R.InProduce.TextSkillCard.exists():
            return Scene(SceneType.SELECT_CARD)

        # P道具选择（兼容「初」与 HIF 选拔赛「獲得するPアイテムを選択してください」）
        logger.verbose("Check PItem select...")
        if R.InProduce.TextPItem.exists() or _is_hif_pitem_dialog():
            return Scene(SceneType.SELECT_PITEM)

        # P饮料选择
        logger.verbose("Check PDrink select...")
        if R.InProduce.TextPDrink.exists():
            # HACK: 有一定概率 scene check 会识别到动画未结束状态的对话框
            # 因此这里加一个短暂的延时，确保动画结束
            # TODO: 也许有更好的方法。此时选择饮料的文本提示已存在，选择按钮也存在，
            # 三个饮料的图标似乎是从左到右依次出现的，最后跳过领取的勾选框才加载出来。
            # 如果此时命中，有可能误识别成没有跳过领取的状态
            sleep(0.3)
            device.screenshot()
            return Scene(SceneType.SELECT_DRINK)

    def _check_fullscreen_dialogs(self) -> Scene | None:
        # 技能卡自选强化
        if R.InProduce.IconTitleSkillCardEnhance.exists():
            return Scene(SceneType.SKILL_CARD_ENHANCE)

        # 技能卡自选删除
        if R.InProduce.IconTitleSkillCardRemoval.exists():
            return Scene(SceneType.SKILL_CARD_REMOVAL)

        # 技能卡自选变更 阶段 1
        if R.InProduce.DialogCardChange1.TipText.exists():
            return Scene(SceneType.SKILL_CARD_CHANGE_1)

        # 技能卡自选变更 阶段 2
        if R.InProduce.DialogCardChange2.Title.exists():
            return Scene(SceneType.SKILL_CARD_CHANGE_2)

    def _check_action_like(self) -> Scene | None:
        """判断行动-like场景，右上角展示目标值的场景"""
        if not R.InProduce.TextReviewCriteria.exists():
            return None

        # 行动选择
        if AnyOf[
            R.InProduce.TextPDiary,
            R.InProduce.ButtonFinalPracticeVisual
        ].exists():
            return Scene(SceneType.ACTION_SELECT)

        # 授業
        if R.InProduce.IconTitleStudy.exists():
            buttons = CommuEventButtonUI().all(False, False)
            if len(buttons) > 1:
                return Scene(SceneType.STUDY)
            else:
                return Scene(SceneType.IDLE)

        # おでかけ
        if R.InProduce.TitleIconOuting.exists():
            buttons = CommuEventButtonUI().all(False, False)
            if len(buttons) > 1:
                return Scene(SceneType.OUTING)
            else:
                return Scene(SceneType.IDLE)

        # 相談
        if R.InProduce.IconTitleConsult.exists():
            return Scene(SceneType.CONSULT)

        # 活動支給
        if R.InProduce.IconTitleAllowance.exists():
            return Scene(SceneType.ALLOWANCE)

        # 差し入れ 不需要额外判断
        # 一直点就能自动处理掉

        # HIF インターバル
        if R.InProduce.HifInterval.Title.exists():
            return Scene(SceneType.HIF_ROUND_INTERVAL)

        # 培育初始饮料、卡片二选一
        ui = CommuEventButtonUI()
        buttons = ui.all(description=False, title=False)
        if len(buttons) > 1:
            # return InitialDrinkOrCardSelectScene(type=SceneType.INITIAL_DRINK_OR_CARD_SELECT, buttons=buttons)
            device.double_click(buttons[0])
            return Scene(SceneType.IDLE)

    def _battle_scene(self) -> Scene | None:
        """判断打牌场景"""
        if AnyOf[
            R.InProduce.TextClearUntil,
            R.InProduce.TextPerfectUntil,
        ].exists():
            return Scene(SceneType.PRACTICE)

        if AnyOf[
            R.InProduce.TextExamRankSmallFirst,
            R.InProduce.TextExamRankLargeFirst,
        ].exists() or (
            ocr.find(contains('残りターン'), rect=R.InProduce.BoxExamTop) is not None
        ):
            return Scene(SceneType.EXAM)

        return None


class Context:
    def __init__(self, page: 'ProducePage', controller: 'ProduceController') -> None:
        self.page = page
        self.controller = controller

    def fetch_owned_skill_cards(self) -> list[SkillCard]:
        """读取持有技能卡列表（multiset：同 id 多份全部保留）。

        流程与 ``tools/owned_cards_longshot_test`` 主路径严格一致：
        打开对话框 → 滚动采集 ContentArea → stitch_strips → 原检框 → match。
        几何实例天然保留重复卡，不依赖按 id 去重。
        """
        # TODO: 准确率大概在 98% 左右。后续需要继续优化
        for _ in Loop():
            if R.InProduce.OwnedSkillCardsDialog.Title.exists():
                break
            elif R.InProduce.OwnedCardsButton.try_click():
                sleep(1)

        content = R.InProduce.OwnedSkillCardsDialog.ContentArea
        content_rect = Rect(
            int(content.x1),
            int(content.y1),
            int(content.x2 - content.x1),
            int(content.y2 - content.y1),
        )
        strips: list[np.ndarray] = []
        scrollbar = R.InProduce.OwnedSkillCardsDialog.Scrollbar.require()
        for _ in scrollbar(step=0.15):
            strips.append(crop_rect(device.screenshot(), content_rect))

        cards: list[SkillCard] = []
        if not strips:
            logger.warning('Owned skill cards: no strips captured.')
        else:
            def _on_fail(rect: Rect) -> None:
                logger.error(f'Failed to match skill card in region {rect}.')

            cards, long_img, stitch_meta, rects = recognize_owned_from_strips(
                strips,
                match_card_region,
                on_fail=_on_fail,
            )
            logger.debug(
                'Owned skill cards stitch: pages=%d long=%sx%s meta=%s',
                len(strips),
                long_img.shape[1],
                long_img.shape[0],
                stitch_meta,
            )
            logger.info(
                'Fetched %d owned skill cards (detected=%d, pages=%d).',
                len(cards),
                len(rects),
                len(strips),
            )

        logger.debug('Closing owned skill cards dialog...')
        for _ in Loop():
            if R.InProduce.OwnedCardsButton.exists():
                break
            if R.InProduce.OwnedSkillCardsDialog.ButtonClose.try_click():
                sleep(1)
        return cards

class DrinkSelectContext(Context):
    """饮料选择相关"""
    @eval_once
    def fetch_select_drink(self) -> SelectDrinkDialog:
        skip_btn = R.InProduce.TextDontClaim.find()
        drinks = [Drink(index=i) for i in range(3)]
        return SelectDrinkDialog(
            can_skip=skip_btn is not None,
            drinks=drinks,
            _skip_button=skip_btn,
        )

    def commit(self, data: SelectDrinkDialog, drink: Drink | None):
        """[饮料选择对话框] 提交

        :param drink: 目标饮料下标。None 表示不选择。
        :raises ValueError: _description_
        """
        if drink is None:
            if not data._skip_button:
                raise ValueError("Cannot skip drink selection: skip button not found.")
            data._skip_button.click()
            sleep(0.5)
            AnyOf[
                R.InProduce.ButtonDontClaim,
                R.InProduce.AcquireBtnDisabled
            ].try_click()
            logger.debug("Skipped PDrink selection.")
            return

        if drink.index < 0 or drink.index >= len(POSTIONS):
            raise ValueError(f"Invalid drink index: {drink.index}")
        for _ in Loop():
            device.click(POSTIONS[drink.index])
            btn = R.InProduce.AcquireBtnDisabled.find()
            if btn:
                sleep(0.5)
                btn.click()
                sleep(2)
                logger.debug(f"Clicked Acquire button for PDrink: {POSTIONS[drink.index]}")
            else:
                break


class CardOption:
    """选卡对话框中的一张可选卡：位置 + 身份。"""
    def __init__(self, rect: Rect, card: 'SkillCard | None' = None):
        self.rect = rect
        self.card = card

    def __repr__(self) -> str:
        name = self.card.name if self.card else '?'
        return f"CardOption({self.rect}, {name})"

class CardSelectContext(Context):
    @eval_once
    def fetch_cards(self) -> list[CardOption]:
        # letters = AnyOf[
        #     R.InProduce.A.q(threshold=0.6),
        #     R.InProduce.M.q(threshold=0.6)
        # ].find_all()
        letters = (
            R.InProduce.A.q(threshold=0.65, region=R.InProduce.SkillCardSelect.CardsBox).find_all()
            + R.InProduce.M.q(threshold=0.65, region=R.InProduce.SkillCardSelect.CardsBox).find_all()
        )
        if not letters:
            return []
        letters.sort(key=lambda x: x.rect.top_left)
        # x 差距小于 30 的视为重复
        filtered_letters = []
        for go in letters:
            for fgo in filtered_letters:
                if abs(go.rect.center.x - fgo.rect.center.x) < 30:
                    break
            else:
                filtered_letters.append(go)
        logger.info(f"Found {len(letters)} -> {len(filtered_letters)} skill cards.")
        letters = filtered_letters

        if False:
            # draw boxes
            img2 = device.screenshot()
            for go in letters:
                cv2.rectangle(img2, go.rect.top_left.xy, go.rect.bottom_right.xy, (0, 255, 0), 2)
            cv2.imshow('Skill Cards', cv2.resize(img2, None, fx=0.5, fy=0.5))
            cv2.waitKey(0)
            cv2.destroyAllWindows()

        from kaa.game_ui.skill_card_select import match_card_region
        from kaa.util.trace import trace_named
        from kaa.game_data.paths import skill_card_path
        from kotonebot.backend.core import cv2_imread
        img = device.screenshot()
        results = []
        for go in letters:
            letter_rect = go.rect
            x1 = letter_rect.center.x - 60
            y1 = letter_rect.y1 - 105
            x2 = letter_rect.center.x + 60
            y2 = letter_rect.y2
            if y1 < 0 or x1 < 0:
                results.append(CardOption(rect=go.rect, card=None))
                continue
            crop = img[y1:y2, x1:x2]
            card = match_card_region(crop)
            if card:
                logger.debug('Card matched: %s', card.name)
            results.append(CardOption(rect=go.rect, card=card))

        from kaa.kaa_context import conf
        if conf().trace.card_select:
            import uuid
            prefix = uuid.uuid4().hex
            card_info = [
                {'name': opt.card.name if opt.card else None, 'id': opt.card._id if opt.card else None}
                for opt in results
            ]
            annotated = img.copy()
            for go, opt in zip(letters, results):
                cv2.rectangle(annotated, (go.rect.x1, go.rect.y1), (go.rect.x2, go.rect.y2), (0, 255, 0), 2)
                if opt.card is not None:
                    card_img = cv2_imread(skill_card_path(opt.card._asset_id))
                    if card_img is not None:
                        card_img = cv2.resize(card_img, (128, 128))
                        h, w = card_img.shape[:2]
                        paste_x = go.rect.x1
                        paste_y = go.rect.y2 + 40
                        if paste_y + h <= annotated.shape[0] and paste_x + w <= annotated.shape[1]:
                            annotated[paste_y:paste_y+h, paste_x:paste_x+w] = card_img
            trace_named('card-select', {
                f'{prefix}_original.png': img,
                f'{prefix}_annotated.png': annotated,
            }, {
                'cards': card_info,
            })

        return results

    @eval_once
    def fetch_recommend_card(self) -> CardOption | None:
        cards = self.fetch_cards()
        if not cards:
            return None
        rec_badges = R.InProduce.TextRecommend.find_all()
        if not rec_badges:
            return None
        card_rects = [c.rect for c in cards]
        badge_rects = [b.rect for b in rec_badges]
        matches = badge.match(card_rects, badge_rects, 'mb')
        logger.debug("Recommend card badge matches: %s", matches)
        for i, m in enumerate(matches):
            if m.badge is not None:
                return cards[i]
        return None

    def commit(self, card_option: CardOption):
        for _ in Loop():
            device.click(card_option.rect)
            btn = R.InProduce.AcquireBtnDisabled.find()
            if btn:
                sleep(0.5)
                btn.click()
                sleep(2)
                logger.debug("Clicked Acquire button for skill card.")
            else:
                break

def _is_hif_pitem_dialog() -> bool:
    return (
        ocr.find(contains('Pアイテムを選択'), rect=Rect(60, 580, 600, 90)) is not None
        or ocr.find(contains('カスタム後を選択'), rect=Rect(60, 660, 600, 90)) is not None
        or (
            ocr.find(contains('カスタマイズ確認'), rect=Rect(20, 400, 220, 80)) is not None
            and ocr.find(contains('実行する'), rect=Rect(220, 1020, 280, 120)) is not None
        )
    )


class PItemSelectContext(Context):
    """PItem 选择 / H.I.F. 客制化强化对话框。

    前置：位于 PItem 选择或 H.I.F. カスタム後を選択 / カスタマイズ確認 页面
    """

    # 预览文本 OCR 区域（覆盖 H.I.F. P物品 / 客制化预览描述卡片）
    _HIF_DESC_RECT = Rect(30, 180, 660, 490)
    _STD_DESC_RECT = Rect(30, 260, 660, 420)

    @eval_once
    def fecth_available_pitems(self) -> list[str]:
        return ['0', '1', '2']

    def _pick_best_index(self, positions: list[Rect], is_hif_pitem: bool) -> int:
        from kaa.tasks.produce.new.play_cards.card_ops import score_pitem_option_text

        session = produce_session()
        desc_rect = self._HIF_DESC_RECT if is_hif_pitem else self._STD_DESC_RECT
        best_idx = 0
        best_score = -1e9
        for idx, pos in enumerate(positions):
            device.click(pos)
            sleep(0.4)
            device.screenshot()
            try:
                texts = ocr.ocr(rect=desc_rect)
                joined = ' '.join(t.text for t in texts)
            except Exception:
                joined = ''
            sc = score_pitem_option_text(joined, session=session)
            logger.info('PItem option #%d score=%.1f text=%s', idx, sc, joined[:90])
            if sc > best_score:
                best_score = sc
                best_idx = idx
        logger.info('PItem smart picker selected option #%d (score=%.1f).', best_idx, best_score)
        return best_idx

    def commit(self, index: int):
        is_hif_pitem = _is_hif_pitem_dialog()
        positions = (
            [Rect(70, 780, 160, 200), Rect(280, 780, 160, 200), Rect(490, 780, 160, 200)]
            if is_hif_pitem
            else PITEM_POSTIONS
        )
        if index < 0 or index >= len(positions):
            raise ValueError(f"Invalid PItem index: {index}")

        is_confirm_only = is_hif_pitem and (
            ocr.find(contains('カスタマイズ確認'), rect=Rect(20, 400, 220, 80)) is not None
        )
        chosen_idx = index
        if not is_confirm_only and len(positions) >= 2:
            try:
                chosen_idx = self._pick_best_index(positions, is_hif_pitem)
            except Exception:
                logger.warning('PItem smart OCR scoring failed; falling back to index=%d.', index, exc_info=True)
                chosen_idx = index

        for _ in Loop():
            if not (is_hif_pitem and ocr.find(contains('カスタマイズ確認'), rect=Rect(20, 400, 220, 80)) is not None):
                device.click(positions[chosen_idx])
                sleep(0.5)
                device.screenshot()
            if is_hif_pitem:
                acquire_txt = (
                    ocr.find(contains('受け取る'), rect=Rect(220, 1020, 280, 120))
                    or ocr.find(contains('実行する'), rect=Rect(220, 1020, 280, 120))
                )
                if acquire_txt:
                    sleep(0.3)
                    device.click(acquire_txt.original_rect)
                    sleep(2)
                    logger.debug(f"Clicked OCR confirm for HIF PItem #{chosen_idx}: {positions[chosen_idx]}")
                else:
                    break
            else:
                btn = R.InProduce.AcquireBtnDisabled.find()
                if btn:
                    sleep(0.3)
                    btn.click()
                    sleep(2)
                    logger.debug(f"Clicked Acquire button for PItem #{chosen_idx}: {positions[chosen_idx]}")
                else:
                    break
            device.screenshot()
            if not (R.InProduce.TextPItem.exists() or _is_hif_pitem_dialog()):
                break


class ActionSelectContext(Context):
    """行动页面相关操作"""
    @eval_once
    def is_final_week(self) -> bool:
        return R.InProduce.ButtonFinalPracticeVisual.exists()

    def fetch_available_actions(self) -> tuple[list[ProduceAction], list[GameObject]]:
        """读取当前可用的行动"""
        session = produce_session()
        assert session is not None, "Produce session is not initialized."
        if isinstance(session.scenario, HajimeScenario) and self.is_final_week():
            # 冲刺周只有 Da Vi Vo 三种行动
            return [
                ProduceAction.DANCE,
                ProduceAction.VOCAL,
                ProduceAction.VISUAL,
            ], [
                R.InProduce.ButtonFinalPracticeDance.q(threshold=0.6).require(),
                R.InProduce.ButtonFinalPracticeVocal.q(threshold=0.6).require(),
                R.InProduce.ButtonFinalPracticeVisual.q(threshold=0.6).require(),
            ]
        else:
            # 否则逐个检测
            # 非课程
            actions: list[tuple[None | list[type[Scenario]], type[Prefab[GameObject]], ProduceAction]] = [
                # 共通
                (None, R.InProduce.Rest, ProduceAction.REST),

                (None, R.InProduce.ButtonIconOuting, ProduceAction.OUTING),
                (None, R.InProduce.ButtonIconConsult, ProduceAction.CONSULT),

                # 初
                ([HajimeScenario], R.InProduce.ButtonIconStudy, ProduceAction.STUDY),
                ([HajimeScenario], R.InProduce.ButtonTextAllowance, ProduceAction.ALLOWANCE),

                # HIF/NIA
                ([NiaScenario, HifScenario], R.InProduce.ButtonIconGift, ProduceAction.GIFT),

                # HIF
                ([HifScenario], R.InProduce.ButtonIconStudyVisualHif, ProduceAction.STUDY_VISUAL_HIF),
                ([HifScenario], R.InProduce.ButtonIconStudyVocalHif, ProduceAction.STUDY_VOCAL_HIF),
                ([HifScenario], R.InProduce.ButtonIconStudyDanceHif, ProduceAction.STUDY_DANCE_HIF),
            ]
            buttons: list[GameObject] = []
            result: list[ProduceAction] = []
            for scenarios, btn, action in actions:
                # 跳过不属于当前场景的行动
                if scenarios is not None:
                    if not any(isinstance(session.scenario, s) for s in scenarios):
                        continue

                if obj := btn.find():
                    result.append(action)
                    buttons.append(obj)

            # 课程与 SP 课程的处理（容忍部分按钮被 SP 徽章/低体力变暗遮挡，绝不用 require() 导致崩溃）
            vo = AnyOf[
                R.InProduce.ButtonPracticeVocal,
                R.InProduce.ButtonPracticeVocalHif
            ].find()
            da = AnyOf[
                R.InProduce.ButtonPracticeDance,
                R.InProduce.ButtonPracticeDanceHif
            ].find()
            vi = AnyOf[
                R.InProduce.ButtonPracticeVisual,
                R.InProduce.ButtonPracticeVisualHif
            ].find()

            lesson_entries: list[tuple[ProduceAction, ProduceAction, GameObject]] = []
            if da is not None:
                lesson_entries.append((ProduceAction.DANCE, ProduceAction.DANCE_SP, da))
            if vo is not None:
                lesson_entries.append((ProduceAction.VOCAL, ProduceAction.VOCAL_SP, vo))
            if vi is not None:
                lesson_entries.append((ProduceAction.VISUAL, ProduceAction.VISUAL_SP, vi))

            if lesson_entries:
                img_now = device.screenshot()
                sp_list = R.InProduce.IconSp.find_all()
                # 判断每个课程按钮的 SP 归属与红色“体力不足（不可点击）”标识
                for normal_act, sp_act, btn_obj in lesson_entries:
                    cx = btn_obj.rect.center[0]
                    # 课程卡片宽约 175px，其右上角体力消耗数字位于 y=915..965, x=cx+15..cx+95
                    unaffordable = False
                    if img_now is not None and img_now.ndim == 3 and img_now.shape[0] >= 965:
                        rx1 = max(0, cx + 15)
                        rx2 = min(img_now.shape[1], cx + 95)
                        cost_patch = img_now[915:965, rx1:rx2].astype('int16')
                        red_px = int(
                            ((cost_patch[:, :, 2] > 180) & (cost_patch[:, :, 1] < 65) & (cost_patch[:, :, 0] < 65)).sum()
                        )
                        if red_px >= 60:
                            unaffordable = True
                    if unaffordable:
                        logger.info("Skipping unaffordable lesson %s (red stamina cost detected).", normal_act.name)
                        continue
                    is_sp = any(abs(sp.rect.center[0] - (cx - 70)) < 65 for sp in sp_list)
                    buttons.append(btn_obj)
                    result.append(sp_act if is_sp else normal_act)
            return result, buttons

    @eval_once
    def fetch_stamina(self) -> tuple[int | None, int | None, float]:
        """读取行动页顶部当前体力 (cur, max, bar_ratio)。"""
        import re
        import numpy as np
        from kaa.tasks.produce.new.play_cards.page import _dddd

        screen = device.screenshot()
        if screen is None or screen.ndim != 3 or screen.shape[0] < 100 or screen.shape[1] < 460:
            return None, None, 1.0

        # 1. 顶部彩色体力条填充占比（纯像素，0.05ms，OCR 失灵时也能兜底）
        bar = screen[22:36, 275:452].astype(np.int16)
        sat = np.maximum(np.maximum(bar[:, :, 2], bar[:, :, 1]), bar[:, :, 0]) - np.minimum(
            np.minimum(bar[:, :, 2], bar[:, :, 1]), bar[:, :, 0]
        )
        bar_ratio = float((sat.mean(axis=0) > 45).mean())

        # 2. 白色描边数字 "cur/max" OCR（如 "4/45"）
        crop = screen[50:92, 330:455]
        white = ((crop[:, :, 0] > 205) & (crop[:, :, 1] > 205) & (crop[:, :, 2] > 205)).astype(np.uint8) * 255
        inv = cv2.resize(255 - white, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_LINEAR)
        cur_hp: int | None = None
        max_hp: int | None = None
        ok, buf = cv2.imencode('.png', inv)
        if ok:
            txt = _dddd().classification(buf.tobytes()) or ''
            m = re.search(r'(\d+)\s*/\s*(\d+)', txt)
            if m:
                c_val, m_val = int(m.group(1)), int(m.group(2))
                if 0 <= c_val <= m_val and 10 <= m_val <= 150:
                    cur_hp, max_hp = c_val, m_val
        return cur_hp, max_hp, bar_ratio

    @eval_once
    def fetch_sensei_tip(self) -> ProduceAction | None:
        """读取老师推荐的行动"""
        if not R.InProduce.IconAsariSenseiAvatar.exists():
            return None

        cd = Countdown(sec=5).start()
        result = None
        for _ in Loop():
            if cd.expired():
                break
            logger.debug('Retrieving recommended lesson...')
            with cropped(device, y1=0.00, y2=0.30):
                if result := AnyOf[
                    R.InProduce.TextSenseiTipDance,
                    R.InProduce.TextSenseiTipVocal,
                    R.InProduce.TextSenseiTipVisual,
                    R.InProduce.TextSenseiTipRest,
                    R.InProduce.TextSenseiTipConsult,
                ].find():
                    break

        logger.debug("image.find_multi: %s", result)
        if result is None:
            logger.debug("No recommended lesson found")
            return None

        result = result.prefab
        if result == R.InProduce.TextSenseiTipDance:
            return ProduceAction.DANCE
        elif result == R.InProduce.TextSenseiTipVocal:
            return ProduceAction.VOCAL
        elif result == R.InProduce.TextSenseiTipVisual:
            return ProduceAction.VISUAL
        elif result == R.InProduce.TextSenseiTipRest:
            return ProduceAction.REST
        elif result == R.InProduce.TextSenseiTipConsult:
            return ProduceAction.CONSULT
        else:
            raise ValueError("Unrecognized sensei tip action.")

    def _read_number(self, box: Rect, *, lang: Literal['jp', 'en'] = 'en') -> int:
        # TODO: 实测这里的模型换成 paddle ocr en v4 效果会更好，目前还是会有误报或 miss
        all_number = ocr.ocr(rect=box, lang=lang, only_rec=True)
        all_number = all_number.squash().numbers()
        if all_number:
            try:
                return int(all_number[0])
            except Exception:
                return 0
        return 0

    @eval_once
    def fetch_perf_metrics(self) -> list[PerformanceMetricsVal]:
        cur_vo = self._read_number(R.InProduce.CurVoValue)
        cur_da = self._read_number(R.InProduce.CurDaValue)
        cur_vi = self._read_number(R.InProduce.CurViValue)
        max_val = self._read_number(R.InProduce.MaxDaValue)

        # 数字合法性检测
        if max_val <= 0:
            logger.error(
                f"行动页上限读数不合理：max={max_val}（应为正数）。"
                f"cur Vo/Da/Vi={cur_vo}/{cur_da}/{cur_vi}。",
                exc_info=True
            )
        else:
            invalid = [
                f"cur_{name}={cur}"
                for name, cur in (("Vo", cur_vo), ("Da", cur_da), ("Vi", cur_vi))
                if cur < 0 or cur > max_val
            ]
            if invalid:
                logger.error(
                    f"行动页当前值读数不合理：{'，'.join(invalid)}，max={max_val}"
                    f"（应满足 0<=cur<=max）。cur Vo/Da/Vi={cur_vo}/{cur_da}/{cur_vi}。",
                    exc_info=True
                )

        return [
            PerformanceMetricsVal(current=cur_vi, max=max_val, lesson=ProduceAction.VISUAL),
            PerformanceMetricsVal(current=cur_da, max=max_val, lesson=ProduceAction.DANCE),
            PerformanceMetricsVal(current=cur_vo, max=max_val, lesson=ProduceAction.VOCAL),
        ]

    def has_sp_lesson(self) -> bool:
        actions = self.fetch_available_actions()[0]
        return (
            ProduceAction.VISUAL_SP in actions or
            ProduceAction.VOCAL_SP in actions or
            ProduceAction.DANCE_SP in actions
        )

    def commit(self, action: 'ProduceAction'):
        _actions = self.fetch_available_actions()
        if action not in _actions[0]:
            raise ValueError(f"Action {action} is not available now.")

        index = _actions[0].index(action)
        button = _actions[1][index]

        if action == ProduceAction.REST: # rest
            # 先等按钮出现
            # 点击休息直到确认对话框出现
            # TODO: 需要一种方法简化这种 pattern
            for _ in Loop():
                if R.InProduce.Rest.try_click():
                    sleep(0.5)
                elif R.InProduce.RestConfirmBtn.exists():
                    break
            # 然后等消失
            for _ in Loop():
                if R.InProduce.RestConfirmBtn.exists():
                    device.click()
                    sleep(0.5)
                else:
                    break

        else:
            for _ in range(3):
                button.click()
                sleep(0.3)

            sleep(2)
            logger.info(f"Entered action: {action}")
            self.controller.wait_disappear(button.prefab)

class PracticeContext(Context):
    def fetch_card_count(self) -> int:
        raise NotImplementedError
        img = device.screenshot()
        return skill_card_count(img)

    def fetch_recommend_card(self, threshold_predicate: Callable[[int, CardDetectResult], bool]):
        raise NotImplementedError
        img = device.screenshot()
        return detect_recommended_card(self.fetch_card_count(), threshold_predicate, img=img)

class ExamContext(Context):
    def is_final_exam(self) -> bool:
        img = device.screenshot()
        roi = R.InProduce.BoxDetectExamType
        roi_img = img[roi.y1:roi.y2, roi.x1:roi.x2]
        # L: 亮度, a: 绿-红, b: 蓝-黄
        # cv2.imshow('roi', roi_img)
        # cv2.waitKey(1)
        lab = cv2.cvtColor(roi_img, cv2.COLOR_BGR2Lab)
        _, a, b = cv2.split(lab)
        # 3. 计算 b 通道（黄蓝色轴）和 a 通道（红绿色轴）的平均值
        avg_b = np.mean(b)
        avg_a = np.mean(a)

        is_final = avg_b > 145 or (avg_b > 138 and avg_a > 135)
        if is_final:
            return True
        else:
            return False


class StudyContext(Context):
    @eval_once
    def is_self_study(self) -> bool:
        """是否为自习课"""
        # [resources/jp\in_purodyuusu\screenshot_study_self_study.png]
        return AnyOf[
            R.InProduce.TextSelfStudyDance,
            R.InProduce.TextSelfStudyVisual,
            R.InProduce.TextSelfStudyVocal
        ].exists()

    @eval_once
    def fetch_options(self):
        ui = CommuEventButtonUI()
        buttons = ui.all()
        if not buttons:
            raise UnrecoverableError("Failed to find any buttons.")
        return buttons

    def commit_self_study(self, lesson: Literal['dance', 'visual', 'vocal']):
        """执行自习课行动"""
        match lesson:
            case 'dance':
                R.InProduce.TextSelfStudyDance.wait().double_click()
            case 'visual':
                R.InProduce.TextSelfStudyVisual.wait().double_click()
            case 'vocal':
                R.InProduce.TextSelfStudyVocal.wait().double_click()
            case _:
                raise ValueError(f"Invalid self study subject: {lesson}")

    def commit(self, index: int):
        """执行非自习课内容"""
        buttons = self.fetch_options()
        target_btn = buttons[index]
        device.double_click(target_btn)
        sleep(2)


class OutingContext(Context):
    @eval_once
    def fetch_options(self):
        ui = CommuEventButtonUI()
        buttons = ui.all()
        return buttons

    def commit(self, index: int):
        buttons = self.fetch_options()
        if index < 0 or index >= len(buttons):
            raise ValueError(f"Invalid outing option index: {index}")
        target_btn = buttons[index]
        logger.debug('Clicking "%s".', target_btn.description)
        # 双击 = 第一次点击建立选中、第二次点击确认执行，与 StudyContext.commit 保持一致。
        device.double_click(target_btn)
        sleep(2)

        cd = Countdown(3).start()
        for _ in Loop():
            if cd.expired():
                break
            if R.InProduce.OutingApMaxOutDialog.Title.exists():
                logger.info("AP max out dialog found.")
                if R.InProduce.OutingApMaxOutDialog.ButtonConfirm.try_click():
                    logger.info("AP max out dialog closed.")
                sleep(0.1)

class ConsultContext(Context):
    # 总超时：超时后记 warning 并返回，把控制权交还给主调度，避免死循环卡住整个培育流程。
    OVERALL_TIMEOUT_SEC = 60.0
    # 点击条目后等待购买 UI 出现的时长。只计时一次、不重置；
    # 超时即视为无可购买项，直接进入结束阶段。
    PURCHASE_WAIT_SEC = 5.0
    # 连续多少次看不到相談标题才认定已离开页面（容忍单帧识别抖动/过场）。
    EXIT_CONFIRM_TICKS = 2

    # 相談页面第1行 4 个技能卡槽位（720x1280 逻辑坐标），用于避免盲买混轴废牌
    SHOP_CARD_SLOTS = (
        Rect(72, 465, 122, 138),
        Rect(226, 465, 122, 138),
        Rect(380, 465, 122, 138),
        Rect(534, 465, 122, 138),
    )

    def _pick_consult_shop_target(self, img: np.ndarray) -> tuple[tuple[int, int], Any] | None:
        """Scan the 4 skill-card shop slots and pick only an on-archetype card with diminishing returns."""
        session = produce_session()
        if session is None:
            return ((R.InProduce.PointConsultFirstItem.x, R.InProduce.PointConsultFirstItem.y), None)

        from kaa.db.auto_eval import get_idol_pitem_triggers
        from kaa.tasks.produce.new.play_cards.expert_strategy import evaluate_card_for_draft

        skin_id = session.idol_card or ''
        deck = session.deck
        archetype = session.archetype
        pitem_ids: set[str] = set()
        for spec in get_idol_pitem_triggers(skin_id):
            pitem_ids.update(spec.target_card_ids)

        best_choice: tuple[tuple[int, float], tuple[int, int], Any] | None = None
        for idx, slot in enumerate(self.SHOP_CARD_SLOTS):
            crop = img[slot.y1:slot.y2, slot.x1:slot.x2]
            try:
                card = match_card_region(crop)
            except Exception:
                card = None
            if card is None:
                continue
            is_pitem = card._id in pitem_ids
            if is_pitem:
                base_tier = -1
            elif deck is not None:
                base_tier = deck.query_priority(card)
            else:
                base_tier = 999
            base_score = evaluate_card_for_draft(card, archetype=archetype, skin_id=skin_id)
            adj_tier, adj_score = session.adjust_draft_priority(
                card,
                base_tier=base_tier,
                base_score=base_score,
                is_pitem_trigger=is_pitem,
            )
            owned = session.drafted_card_counts.get(card._id, 0)
            logger.info(
                'Consult shop slot #%d: %s (adj_tier=%d, adj_score=%.1f, owned=%d)',
                idx,
                card.name,
                adj_tier,
                adj_score,
                owned,
            )
            # Only buy on-archetype cards that are NOT already over-duplicated!
            if (adj_tier <= 2 or adj_score >= 12000.0) and adj_score > 0.0:
                key = (adj_tier, -adj_score)
                if best_choice is None or key < best_choice[0]:
                    best_choice = (key, (slot.center.x, slot.center.y), card)

        if best_choice is not None:
            logger.info('Consult picked on-archetype card %s at %s.', best_choice[2].name, best_choice[1])
            return best_choice[1], best_choice[2]
        logger.info('Consult found no needed on-archetype shop cards; skipping purchase to preserve deck purity.')
        return None

    def commit(self):
        """执行相談并阻塞等待离开相談页面。

        结束条件（状态判定）：连续 EXIT_CONFIRM_TICKS 次看不到相談标题，即视为已离开。
        超时则记 warning 返回，由主调度继续处理当前画面。
        """
        overall_cd = Countdown(sec=self.OVERALL_TIMEOUT_SEC).start()
        init_img = device.screenshot()
        picked = self._pick_consult_shop_target(init_img)
        target_pt = picked[0] if picked is not None else None
        target_card = picked[1] if picked is not None else None
        if target_pt is not None:
            device.click(target_pt[0], target_pt[1])
            sleep(0.3)
        purchase_cd = Countdown(sec=self.PURCHASE_WAIT_SEC).start()
        purchase_clicked = False
        purchase_confirmed = target_pt is None
        exit_missing = 0
        for _ in Loop():
            if overall_cd.expired():
                logger.warning(
                    "Consult timed out after %ss. Returning to dispatch.",
                    self.OVERALL_TIMEOUT_SEC,
                )
                return
            img = device.screenshot()
            # 中断处理（跳过未读交流等），与 pump_interrupts_until 保持一致
            ProduceInterrupt._check_skip_commu(img)

            if purchase_cd.expired():
                # 等待购买确认超时：视为无可购买项，直接进入结束阶段。
                # 注意：此处不再重置 purchase_cd，避免计时器永远到不了期的活锁。
                purchase_confirmed = True

            # 购买确认对话框
            if dialog.yes():
                if purchase_clicked:
                    purchase_confirmed = True
                    sess = produce_session()
                    if sess is not None and target_card is not None:
                        sess.record_acquired_card(target_card)
                continue

            # 点击购买按钮
            if not purchase_confirmed and R.InProduce.ButtonIconExchange.q(enabled=True).try_click():
                purchase_clicked = True
                continue

            # P物品触发子界面（如秋千「ゆうじょーのきろく」买好印象卡后立即弹出强化/删除/选卡界面）时立刻交还主调度
            if (
                R.InProduce.IconTitleSkillCardEnhance.exists()
                or R.InProduce.IconTitleSkillCardRemoval.exists()
                or R.InProduce.TextSkillCard.exists()
            ):
                logger.info("Consult interrupted by P-item card dialog; returning to dispatch.")
                return

            # 已离开相談页面则结束（状态判定，需连续命中以容忍抖动）
            if not R.InProduce.IconTitleConsult.exists():
                exit_missing += 1
                if exit_missing >= self.EXIT_CONFIRM_TICKS:
                    logger.info("Consult exited.")
                    return
                continue
            exit_missing = 0

            # 购买已确认则尝试结束相談；若结束按钮被「〇〇を強化しました」等P物品弹窗遮挡则点击弹窗关闭
            if purchase_confirmed:
                if not R.InProduce.ButtonEndConsult.try_click():
                    device.click(360, 1000)
                    sleep(0.5)
                continue

            # 仍未确认购买：重复点击目标条目以触发对话框
            if target_pt is not None:
                device.click(target_pt[0], target_pt[1])
                sleep(0.3)


class AllowanceContext(Context):
    def claim(self):
        if R.InProduce.LootboxSliverLock.try_click():
            sleep(1)
        skip()


class PDrinkMaxContext(Context):
    """P饮料到达上限弹窗上下文"""
    pass


class PDrinkMaxConfirmContext(Context):
    """P饮料到达上限确认弹窗上下文"""
    pass


class NetworkErrorContext(Context):
    """网络错误弹窗上下文"""
    pass


class DateChangeContext(Context):
    """日期变更弹窗上下文"""
    pass


class SkillFullScreenDialogContext(Context):
    def __init__(
        self,
        page: 'ProducePage',
        controller: 'ProduceController',
        confirm_btn: type[Prefab[Any]] | BoundPrefab[Any, Any],
        card_area: Rect | None = None
    ) -> None:
        super().__init__(page, controller)
        self.confirm_btn = confirm_btn
        self.card_area = card_area

    @eval_once
    def fetch_cards(self):
        """定位全屏卡片网格中的所有候选卡并按阅读顺序排序（不再只截断 cards[0]）。"""
        raw = (
            R.InProduce.A.q(region=self.card_area).find_all()
            + R.InProduce.M.q(region=self.card_area).find_all()
        )
        if not raw:
            raise UnrecoverableError("No skill card found in the specified area.")
        # 去重同一张卡附近重复命中的 A/M 图标
        raw.sort(key=lambda x: (x.rect.y1 // 40, x.rect.x1))
        deduped: list[GameObject] = []
        for go in raw:
            if any(
                abs(go.rect.center.x - prev.rect.center.x) < 35
                and abs(go.rect.center.y - prev.rect.center.y) < 35
                for prev in deduped
            ):
                continue
            deduped.append(go)
        return deduped

    def _recognize_all(self, card_objects: list[GameObject]) -> list[tuple[GameObject, SkillCard | None]]:
        """批量识别对话框内所有候选卡面对应的 SkillCard。"""
        img = device.screenshot()
        h, w = img.shape[:2]
        recognized: list[tuple[GameObject, SkillCard | None]] = []
        for go in card_objects:
            lr = go.rect
            x1 = max(0, lr.center.x - 60)
            y1 = max(0, lr.y1 - 105)
            x2 = min(w, lr.center.x + 60)
            y2 = min(h, lr.y2)
            card: SkillCard | None = None
            if x2 - x1 >= 30 and y2 - y1 >= 30:
                try:
                    card = match_card_region(img[y1:y2, x1:x2])
                except Exception:
                    card = None
            recognized.append((go, card))
        return recognized

    def commit(self, index: int):
        cards = self.fetch_cards()
        cards[min(index, len(cards) - 1)].click()
        self.confirm_btn.wait().click()
        sleep(1)


class SkillCardEnhanceContext(SkillFullScreenDialogContext):
    def __init__(self, page: 'ProducePage', controller: 'ProduceController') -> None:
        super().__init__(page, controller, R.InProduce.ButtonEnhance.q(enabled=True))

    @eval_once
    def fetch_required_count(self) -> int:
        """读入需要选择的卡片张数"""
        raise NotImplementedError

    def commit(self, index: int = 0):
        """识别整屏候选卡，按真实 DB 强化增益（card+ vs card）+ 核心优先级从高到低依次强化。"""
        from kaa.tasks.produce.new.play_cards.card_ops import score_card_for_enhance

        cards = self.fetch_cards()
        if not cards:
            logger.info("No skill cards found for enhance")
            return

        session = produce_session()
        recognized = self._recognize_all(cards)
        scored = [
            (score_card_for_enhance(card, session), go, card)
            for go, card in recognized
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        logger.info(
            'SkillCardEnhance ranked %d candidates: %s',
            len(scored),
            [(c.name if c else '?', round(sc, 1)) for sc, _, c in scored[:6]],
        )

        # 按价值从高到低逐张点击，自动跳过已强化（ButtonEnhance 灰置）的卡片
        for sc, go, card in scored:
            device.click(go)
            sleep(0.45)
            device.screenshot()
            if R.InProduce.ButtonEnhance.q(enabled=True, threshold=0.7).try_click():
                sleep(0.5)
                logger.info(
                    'Enhanced top priority card: %s (enhance_score=%.1f).',
                    card.name if card else 'unknown',
                    sc,
                )
                return
        logger.warning('No enhanceable card triggered ButtonEnhance after checking all %d cards.', len(scored))


class SkillCardRemovalContext(SkillFullScreenDialogContext):
    def __init__(self, page: 'ProducePage', controller: 'ProduceController') -> None:
        super().__init__(page, controller, R.InProduce.ButtonRemove)

    def commit(self, index: int = 0):
        """识别整屏候选卡，专删烦恼卡 > 可重复基本白卡 > 混轴废牌，严禁误删核心 SSR/专属卡。"""
        from kaa.tasks.produce.new.play_cards.card_ops import score_card_for_removal

        cards = self.fetch_cards()
        if not cards:
            logger.info("No skill cards found for removal")
            return

        session = produce_session()
        recognized = self._recognize_all(cards)
        scored = [
            (score_card_for_removal(card, session), go, card)
            for go, card in recognized
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        logger.info(
            'SkillCardRemoval ranked %d candidates (highest=delete first): %s',
            len(scored),
            [(c.name if c else '?', round(sc, 1)) for sc, _, c in scored[:6]],
        )

        best_sc, target, best_card = scored[0]
        logger.info(
            'Removing card: %s (removal_score=%.1f).',
            best_card.name if best_card else 'unknown',
            best_sc,
        )
        device.click(target)
        for _ in Loop():
            if R.InProduce.ButtonRemove.try_click():
                logger.debug("Remove button clicked.")
                break
        logger.debug("Handle skill card removal finished.")


class SkillCardChangeContext(SkillFullScreenDialogContext):
    def __init__(self, page: 'ProducePage', controller: 'ProduceController', stage: Literal[1, 2]) -> None:
        super().__init__(page, controller, R.InProduce.ButtonRemove, R.InProduce.DialogCardChange2.BoxCardArea)
        self.stage = stage

    @override
    def commit(self, index: int):
        raise ValueError('Call commit_stage1 or commit_stage2 instead of commit for SkillCardChangeContext.')

    def commit_stage1(self, index: int = 0):
        """提交阶段1：识别所有可选新卡，优先拿高价值同流派新卡（含边际递减）。"""
        from kaa.tasks.produce.new.play_cards.card_ops import score_card_for_change_pick

        session = produce_session()
        picked_once = False
        for _ in Loop():
            if R.InProduce.DialogCardChange1.ButtonNext.q(enabled=True).try_click():
                logger.debug("Change stage 1 next button clicked.")
                sleep(1)
            elif R.InProduce.DialogCardChange2.Title.exists():
                logger.debug("Skill card change stage 2 detected.")
                break
            else:
                letters = (
                    R.InProduce.A.q(threshold=0.65, region=R.InProduce.DialogCardChange1.BoxCardLetters).find_all()
                    + R.InProduce.M.q(threshold=0.65, region=R.InProduce.DialogCardChange1.BoxCardLetters).find_all()
                )
                if not letters:
                    logger.error('SkillCardChangeContext stage 1 no cards found')
                    return []
                recognized = self._recognize_all(letters)
                ranked = sorted(
                    recognized,
                    key=lambda item: score_card_for_change_pick(item[1], session),
                )
                best_go, best_card = ranked[0]
                if not picked_once:
                    logger.info(
                        'SkillCardChange stage 1 picked new card: %s (candidates=%s)',
                        best_card.name if best_card else '?',
                        [c.name if c else '?' for _, c in ranked],
                    )
                    if session is not None and best_card is not None:
                        session.record_acquired_card(best_card)
                    picked_once = True
                device.click(best_go)
                sleep(1)

    def commit_stage2(self, index: int = 0):
        """提交阶段2：识别整屏手牌库，专挑最差的基础白卡/废牌去替换，绝不换掉核心卡。"""
        from kaa.tasks.produce.new.play_cards.card_ops import score_card_for_removal

        cards = self.fetch_cards()
        if not cards:
            logger.info("No skill cards found for changing")
            return

        session = produce_session()
        recognized = self._recognize_all(cards)
        scored = [
            (score_card_for_removal(card, session), go, card)
            for go, card in recognized
        ]
        scored.sort(key=lambda item: item[0], reverse=True)
        best_sc, target, best_card = scored[0]
        logger.info(
            'SkillCardChange stage 2 replacing worst card: %s (removal_score=%.1f, top=%s)',
            best_card.name if best_card else '?',
            best_sc,
            [(c.name if c else '?', round(sc, 1)) for sc, _, c in scored[:5]],
        )

        device.click(target)
        for _ in Loop():
            if R.InProduce.DialogCardChange2.ButtonConfirm.try_click():
                logger.debug("Change confirm clicked.")
                sleep(1)
            elif R.InProduce.DialogCardChangeConfirm.TItle.exists():
                logger.debug("Skill card change confirm dialog detected.")
                if R.InProduce.DialogCardChangeConfirm.ButtonConfirm.try_click():
                    logger.debug("Change final confirm clicked.")
                    sleep(1)
            else:
                break
        logger.debug("Handle skill card change finished.")


class HifRoundIntervalContext(Context):
    def end(self):
        for _ in Loop():
            if R.InProduce.HifIntervalConfirm.Title.exists():
                logger.info("Hif round interval confirm dialog detected.")
                if R.InProduce.HifIntervalConfirm.ButtonConfirm.try_click():
                    logger.debug("Hif round interval confirm button clicked.")
                    sleep(1)
                    continue
            elif R.InProduce.HifInterval.ButtonEnd.try_click():
                logger.info("Hif round interval end button detected.")
                sleep(1)
                continue
            elif not R.InProduce.HifInterval.Title.exists():
                logger.info("Hif round interval exited.")
                break
            skip()

class ProduceEndContext(Context):
    """培育结算"""
    pass

class ProducePage(
        _SceneCheckMixin,
    ):
    def __init__(self) -> None:
        pass

if __name__ == '__main__':
    from kotonebot.debug.mock import MockDevice
    from kotonebot.backend.context.context import init_context, manual_context
    # d = MockDevice()
    # d.load_image(r'E:\GithubRepos\KotonesAutoAssistant\dump_tmp\1766923332.9383092-EXAM.png')
    # d.load_image(r'b.png')
    # init_context(target_device=d, force=True)
    # with manual_context():
    #     ret = AnyOf[
    #         R.InProduce.TextExamRankSmallFirst,
    #         R.InProduce.TextExamRankLargeFirst,
    #     ].find()
    #     # print(ret)
    # import cv2
    # from kotonebot.backend.image import find
    # img = cv2.imread(r'b.png')
    # assert img is not None
    # print(find(img, R.InProduce.TextExamRankLargeFirst.template, threshold=0))
    # print(find(img, R.InProduce.TextExamRankLargeFirst.template, threshold=0, rect=R.InProduce.TextExamRankLargeFirst.template.slice_rect))

    from kaa.kaa_context import init_produce_session
    from kaa.tasks.produce.session import ProduceSession
    init_produce_session(ProduceSession('', HifScenario.MAIN, True))
    device.screenshot()
    ctx = SkillCardChangeContext(ProducePage(), None, 1)
    # ctx.commit_stage1(0)
    ctx.commit_stage2(0)

    # ui = CommuEventButtonUI()
    # buttons = ui.all()
    # 1

    # img = device.screenshot()
    # import cv2
    # # 查找边缘
    # edges = cv2.Canny(img, 100, 250)
    # # 二值化
    # binary = cv2.threshold(img, 127, 255, cv2.THRESH_BINARY)[1]
    # # cv2.imshow('Edges', cv2.resize(edges, None, fx=0.75, fy=0.75))
    # cv2.imwrite('edges.png', edges)
    # cv2.imwrite('binary.png', binary)
    # # cv2.waitKey(0)
    # # cv2.destroyAllWindows()

    # while True:
    #     img = device.screenshot()
    #     edges = cv2.Canny(img, 240, 250)
    #     binary = cv2.threshold(img, 127, 255, cv2.THRESH_BINARY)[1]
    #     cv2.imshow('Edges', cv2.resize(edges, None, fx=0.75, fy=0.75))
    #     cv2.imshow('Binary', cv2.resize(binary, None, fx=0.75, fy=0.75))
    #     if cv2.waitKey(1) & 0xFF == ord('q'):
    #         break
