"""培育流程策略抽象基类。

策略（Strategy）负责对培育流程中各个场景（授業、外出、考试、行动选择等）
做出决策并驱动 Controller 执行。不同策略可继承 :class:`ProduceStrategy`
并覆盖相应钩子方法，以实现不同的培育自动化逻辑。
"""

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from kaa.tasks.actions.scenes import at_home
from kotonebot import logging, Loop, device, sleep, ocr, contains, image
from kotonebot.primitives import Rect

from kaa.game_ui import WhiteFilter, dialog
from kaa.kaa_context import produce_solution
from kaa.tasks.actions.commu import handle_unread_commu
from kaa.tasks import R

if TYPE_CHECKING:
    from ..page import (
        DrinkSelectContext, ActionSelectContext,
        PracticeContext, ExamContext, CardSelectContext, PItemSelectContext,
        StudyContext, OutingContext, ConsultContext, AllowanceContext,
        SkillCardEnhanceContext, SkillCardRemovalContext,
        PDrinkMaxContext, PDrinkMaxConfirmContext, DateChangeContext,
        SkillCardChangeContext, HifRoundIntervalContext, ProduceEndContext
    )
    from ..controller import ProduceController

logger = logging.getLogger(__name__)

class ProduceStrategy(ABC):
    """培育流程策略抽象基类。

    定义所有培育策略必须（或可选）实现的钩子方法。Controller 在识别到对应场景后
    会调用相应钩子，由具体策略决定如何操作。
    """

    def __init__(self, controller: 'ProduceController') -> None:
        self.controller = controller
        self.page = controller.page

    @abstractmethod
    def on_study(self, ctx: 'StudyContext'):
        """处理授業场景的决策。"""

    @abstractmethod
    def on_action_select(self, ctx: 'ActionSelectContext'):
        """处理行动选择页的决策。"""

    @abstractmethod
    def on_practice_entered(self, ctx: 'PracticeContext'):
        """处理进入练习战后的流程。"""

    @abstractmethod
    def on_exam_entered(self, ctx: 'ExamContext'):
        """处理进入考试后的流程。"""

    @abstractmethod
    def on_select_card(self, ctx: 'CardSelectContext'):
        """处理技能卡选择。"""

    @abstractmethod
    def on_outing(self, ctx: 'OutingContext'):
        """处理外出事件选择。"""
        pass

    @abstractmethod
    def on_consult(self, ctx: 'ConsultContext'):
        pass

    @abstractmethod
    def on_allowance(self, ctx: 'AllowanceContext'):
        pass

    @abstractmethod
    def on_pdrink_max(self, ctx: 'PDrinkMaxContext'):
        """处理 P饮料到达上限弹窗。"""
        pass

    @abstractmethod
    def on_pdrink_max_confirm(self, ctx: 'PDrinkMaxConfirmContext'):
        """处理 P饮料到达上限确认弹窗。"""
        pass

    @abstractmethod
    def on_date_change(self, ctx: 'DateChangeContext'):
        """处理日期变更弹窗。"""
        pass

    @abstractmethod
    def on_select_drink(self, ctx: 'DrinkSelectContext'):
        """处理饮料选择。"""
        pass

    @abstractmethod
    def on_select_pitem(self, ctx: 'PItemSelectContext'):
        """处理 P道具选择。"""
        pass

    @abstractmethod
    def on_skill_card_enhance(self, ctx: 'SkillCardEnhanceContext'):
        """处理技能卡自选强化。"""
        pass

    @abstractmethod
    def on_skill_card_removal(self, ctx: 'SkillCardRemovalContext'):
        """处理技能卡自选删除。"""
        pass

    @abstractmethod
    def on_skill_card_change(self, ctx: 'SkillCardChangeContext'):
        """处理技能卡自选变更"""
        pass

    @abstractmethod
    def on_practice_exited(self):
        """练习战场景退出后的回调。"""
        pass

    def try_handle_commu(self, img) -> bool:
        """尝试处理交流事件。

        :return: 是否已处理交流事件。
        """
        if produce_solution().data.skip_commu and handle_unread_commu(img):
            return True
        return False

    def on_produce_end(self, ctx: 'ProduceEndContext'):
        """处理培育结算场景（兼容横屏通关 Live 跳过、选封面、生成记忆与活动结算）"""
        for _ in Loop(interval=1):
            img = device.screenshot()
            # 横屏 Live 演出：安全点击并跳过演出，不触发竖屏矩形越界
            if img is not None and img.shape[1] > img.shape[0]:
                h, w = img.shape[:2]
                if skip_btn := ocr.find(contains('スキップ')):
                    logger.info("Skipping landscape live via OCR.")
                    device.click(skip_btn)
                elif ok_btn := ocr.find(contains('OK')):
                    logger.info("Confirming landscape live skip via OK.")
                    device.click(ok_btn)
                elif dec_btn := ocr.find(contains('決定')):
                    logger.info("Confirming landscape live skip via 決定.")
                    device.click(dec_btn)
                else:
                    # 点击画面唤出右上角跳过按钮，同时尝试点击右上角跳过区
                    device.click(w // 2, h // 2)
                    sleep(0.4)
                    device.click(int(w * 0.92), int(h * 0.08))
                sleep(0.8)
                continue

            if at_home():
                logger.info("Back to home after produce end.")
                ctx.controller.abort()
                break

            # H.I.F. 選抜試験结算后会停在「開始確認 / H.I.F本戦へ」页，点左下角主页按钮返回首页以支持连续自主循环
            if ocr.find(contains('H.I.F本戦へ'), rect=Rect(220, 1030, 280, 90)) is not None:
                logger.info("H.I.F. Qualify finished (on H.I.F本戦へ confirm screen). Returning to Home.")
                if not R.Common.ButtonHome.try_click():
                    device.click(96, 1216)
                sleep(1.5)
                continue

            # 竖屏 Live 跳过按钮与确认框
            if image.find(R.Produce.ButtonSkipLive.template, preprocessors=[WhiteFilter()]):
                logger.info("Skipping live.")
                device.click()
            elif R.Produce.TextSkipLiveDialogTitle.exists():
                logger.info("Confirming skip live.")
                R.Common.IconButtonCheck.try_click()
            # 记忆评分日志
            elif R.InProduce.ProduceScore.TitleText.exists():
                score = ocr.ocr(rect=R.InProduce.ProduceScore.ScoreTextArea).squash().numbers()
                logger.info("Produce score detected: %s", score)
                if not R.InProduce.ButtonNextNoIcon.try_click():
                    device.click_center()
            # 生成记忆
            elif R.InProduce.End.ButtonGenerate.try_click():
                logger.info("Clicked generate memory.")
            elif gen_btn := ocr.find(contains('生成'), rect=Rect(180, 1020, 360, 180)):
                logger.info("Clicked OCR 生成 memory.")
                device.click(gen_btn)
            elif R.Produce.SaveMemoPic.Title.exists():
                logger.info("Save memory picture dialog detected. Click to close.")
                if R.Produce.SaveMemoPic.ButtonConfirm.try_click():
                    logger.debug("Clicked confirm button in save memory picture dialog.")
                    sleep(3)
            # 封面确认框 / 通用決定 / 完了 / 次へ / 閉じる（优先于未读交流检测，避免事件进度页误判快进图标）
            elif R.Common.ButtonConfirm.q(threshold=0.8).try_click():
                logger.info("Clicked Confirm button in produce end.")
                sleep(1)
            elif R.InProduce.ButtonComplete.try_click():
                logger.info("Clicked Complete button in produce end.")
                sleep(1)
            elif R.InProduce.ButtonNextNoIcon.try_click():
                logger.info("Clicked 'Next' button in produce end scene.")
            elif R.Common.ButtonNextNoIcon.q(enabled=True).try_click():
                logger.info("Clicked Common Next button in produce end.")
            elif next_txt := ocr.find(contains('次へ'), rect=Rect(200, 1040, 320, 160)):
                logger.info("Clicked OCR 次へ in produce end.")
                device.click(next_txt)
            elif R.Common.ButtonIconClose.try_click():
                logger.info("Activity award claim dialog found. Clicked to close.")
            elif R.Common.ButtonClose.try_click():
                logger.info("Close button found in produce end. Clicked to close.")
            elif R.InProduce.ButtonCancel.exists():
                logger.info("Follow producer dialog found. Click to close.")
                if produce_solution().data.follow_producer:
                    logger.info("Follow producer")
                    R.InProduce.ButtonFollowNoIcon.wait().click()
                else:
                    logger.info("Skip follow producer")
                    device.click()
            elif R.Common.ButtonOK.exists():
                logger.info("OK button found. Click to close.")
                device.click()
            elif dialog.no():
                logger.info("Dismissed dialog in produce end.")
            elif handle_unread_commu(img):
                logger.info("Skipping unread commu in produce end.")
            else:
                device.click_center()


class HifProduceStrategy(ProduceStrategy):
    """HIF 培育策略基类。"""

    def on_hif_round_interval(self, ctx: 'HifRoundIntervalContext'):
        raise NotImplementedError()
