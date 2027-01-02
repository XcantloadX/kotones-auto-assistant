import re
from typing import Any, NamedTuple
from functools import lru_cache
from typing_extensions import deprecated

import cv2
from cv2.typing import MatLike
from kotonebot.backend.image import find
from kotonebot.primitives import Rect
from kotonebot import logging, device, Loop, Countdown

from kaa.tasks import R
from .ui import CardGameObject, locate_cards
from kaa.tasks.produce.new.page import eval_once

logger = logging.getLogger(__name__)
HUD_HEIGHT = 226
_EXAM_TURN_DIAL_BOX = Rect(32, 69, 58, 44)
_EXAM_HP_BOX = Rect(568, 208, 66, 42)
_EXAM_GENKI_BOX = Rect(665, 177, 40, 33)
_MAX_VALID_REMAINING_TURNS = 20


@lru_cache(maxsize=1)
def _dddd():
    import ddddocr
    return ddddocr.DdddOcr(show_ad=False)


def _digits_from_image(img: MatLike) -> list[int]:
    if img is None or img.size == 0:
        return []

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img
    gray = cv2.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_LINEAR)
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

    ok, buf = cv2.imencode(".png", bw)
    if not ok:
        return []

    text = _dddd().classification(buf.tobytes())
    nums = re.findall(r"\d+", text or "")
    return [int(n) for n in nums]


def _fetch_int(box: Rect, screen: MatLike | None = None) -> int | None:
    if screen is None:
        screen = device.screenshot()
    crop = screen[box.y1:box.y2, box.x1:box.x2]
    nums = _digits_from_image(crop)
    return nums[0] if nums else None


def _has_exam_turn_dial(screen: MatLike) -> bool:
    if screen is None or screen.ndim != 3 or screen.shape[0] < 113 or screen.shape[1] < 90:
        return False
    sub = screen[75:108, 38:84].astype('int16')
    b = sub[:, :, 0]
    g = sub[:, :, 1]
    r = sub[:, :, 2]
    navy_ratio = float(((b > r + 15) & (r < 75) & (g < 75) & (b < 110)).mean())
    return navy_ratio >= 0.30


def _fetch_remaining_turns(screen: MatLike | None = None) -> int | None:
    if screen is None:
        screen = device.screenshot()
    box = _EXAM_TURN_DIAL_BOX if _has_exam_turn_dial(screen) else R.InProduce.InLesson.BoxRemainingTurns
    crop = screen[box.y1:box.y2, box.x1:box.x2]
    nums = _digits_from_image(crop)
    if not nums:
        return None
    val = nums[0]
    if 1 <= val <= _MAX_VALID_REMAINING_TURNS:
        return val
    return None


def _fetch_hp(screen: MatLike | None = None) -> int | None:
    if screen is None:
        screen = device.screenshot()
    box = _EXAM_HP_BOX if _has_exam_turn_dial(screen) else R.InProduce.InLesson.BoxHp
    return _fetch_int(box, screen)


def _fetch_genki(screen: MatLike | None = None) -> int | None:
    if screen is None:
        screen = device.screenshot()
    box = _EXAM_GENKI_BOX if _has_exam_turn_dial(screen) else R.InProduce.InLesson.BoxGenki
    return _fetch_int(box, screen)


def _white_digits_from_crop(crop: MatLike) -> int | None:
    """Extract white outlined HUD numbers (robust against bright sky/stage backgrounds)."""
    if crop is None or crop.size == 0 or crop.ndim != 3:
        return None
    white_mask = (
        (crop[:, :, 0] > 210)
        & (crop[:, :, 1] > 210)
        & (crop[:, :, 2] > 210)
    ).astype('uint8') * 255
    nums = _digits_from_image(255 - white_mask)
    if nums:
        return nums[0]
    nums_raw = _digits_from_image(crop)
    return nums_raw[0] if nums_raw else None


def _fetch_review(screen: MatLike | None = None) -> int | None:
    """Read live Good Impression (好印象) stack count from left-side slot 0 on Logic exams."""
    if screen is None:
        screen = device.screenshot()
    if screen is None or screen.ndim != 3 or screen.shape[0] < 365 or screen.shape[1] < 140:
        return None
    if not _has_exam_turn_dial(screen):
        return None
    icon = screen[235:285, 18:72].astype('int16')
    blue_px = int(((icon[:, :, 0] > 180) & (icon[:, :, 0] - icon[:, :, 2] > 55) & (icon[:, :, 1] > 110)).sum())
    if blue_px < 600:
        # Faded white thumbs-up icon => active Logic exam with 0 Good Impression
        white_px = int(((icon[:, :, 0] > 225) & (icon[:, :, 1] > 225) & (icon[:, :, 2] > 225)).sum())
        return 0 if white_px >= 120 else None
    val = _white_digits_from_crop(screen[262:296, 54:112])
    if val is not None and 0 <= val <= 300:
        return val
    return None


def _fetch_aggressive(screen: MatLike | None = None) -> int | None:
    """Read live Motivation (やる気) stack count from left-side slot 1 when present."""
    if screen is None:
        screen = device.screenshot()
    if screen is None or screen.ndim != 3 or screen.shape[0] < 365 or screen.shape[1] < 140:
        return None
    if not _has_exam_turn_dial(screen):
        return None
    icon = screen[298:348, 18:72].astype('int16')
    blue_px = int(((icon[:, :, 0] > 180) & (icon[:, :, 0] - icon[:, :, 2] > 55) & (icon[:, :, 1] > 110)).sum())
    if blue_px < 600:
        return None
    # Guard against timed buffs (e.g. '1ターン 50%') sliding into slot 1:
    # timed buffs have white text in the UPPER-right (y=300..324, x=76..135); stack counters do not.
    upper_right = screen[300:324, 76:135]
    upper_white = int(
        ((upper_right[:, :, 0] > 220) & (upper_right[:, :, 1] > 220) & (upper_right[:, :, 2] > 220)).sum()
    )
    if upper_white > 140:
        return None
    val = _white_digits_from_crop(screen[326:360, 54:112])
    if val is not None and 0 <= val <= 200:
        return val
    return None


class HudInfo(NamedTuple):
    remaining_turns: int | None
    hp: int | None
    genki: int | None
    review: int | None = None
    aggressive: int | None = None

def _screenshot_hud() -> MatLike:
    screen = device.screenshot()
    h, w, _ = screen.shape
    hud = screen[h - HUD_HEIGHT : h, 0 : w]
    return hud

class LessonBattleContext:
    """课程打牌页面"""

    @eval_once
    def fetch_remaining_turns(self) -> int | None:
        """获取剩余回合数"""
        return _fetch_remaining_turns()
    
    @eval_once
    def fetch_hp(self) -> int | None:
        """获取当前体力"""
        return _fetch_hp()
    
    @eval_once
    def fetch_stamina(self) -> int | None:
        """获取当前元气值"""
        return _fetch_genki()
    
    @eval_once
    def fetch_all(self):
        screen = device.screenshot()
        remaining_turns = _fetch_remaining_turns(screen)
        hp = _fetch_hp(screen)
        genki = _fetch_genki(screen)
        review = _fetch_review(screen)
        aggressive = _fetch_aggressive(screen)
        return HudInfo(remaining_turns, hp, genki, review, aggressive)
    
    @eval_once
    def fetch_hands(self):
        """获取手牌信息"""
        img = device.screenshot()
        cards = locate_cards(img)
        return cards

    def commit(self, card: CardGameObject):
        card.double_click()

    @deprecated('考试与冲刺周冲刺阶段里，背景是动态的，因此效果不佳')
    def wait_stablized(self, *, timeout: float = float('inf'), interval: float = 0.5, stable_time: float = 3) -> bool:
        """
        等待 HUD 展示稳定。用于等待下一次出牌开始。

        :param timeout: 最长等待时间，单位秒
        :param interval: 每次检查间隔时间，单位秒
        :param stable_time: HUD 稳定持续时间，单位秒。只有当 HUD 在该时间内保持不变，才认为稳定。
        :return: 如果在超时时间内 HUD 稳定则返回 True，否则返回 False。
        """
        hud = _screenshot_hud()
        stable_cd = Countdown(stable_time)
        for _ in Loop(timeout=timeout, interval=interval):
            new_hud = _screenshot_hud()
            if find(hud, new_hud, threshold=0.9) is not None:
                stable_cd.start()
                if stable_cd.expired():
                    return True
            else:
                stable_cd.reset()
            hud = new_hud
            
        return False



if __name__ == "__main__":
    from pprint import pprint
    from time import time
    print("Fetching all HUD info...")
    while True:
        start = time()
        ctx = LessonBattleContext()
        # ctx.wait_stablized(stable_time=1)
        info = ctx.fetch_all()
        end = time()
        print(f"Fetched in {end - start:.2f} seconds:")
        pprint(info)
        pprint(ctx.fetch_hands())
    # print("Remaining Turns:", ctx.fetch_remaining_turns())
    # print("HP:", ctx.fetch_hp())
    # print("Genki:", ctx.fetch_genki())
    # print("Waiting for stabilized...")
    # if ctx.wait_stablized(timeout=30):
    #     print("Page stabilized.")
    # else:
    #     print("Timeout waiting for page to stabilize.")