from dataclasses import dataclass
from functools import cached_property
import os
import cv2
import logging
from typing import Callable
from typing_extensions import override

from cv2.typing import MatLike
from kaa.db.constants import CharacterId
from kotonebot import image
from kotonebot.primitives import Rect
from kotonebot.core import GameObject
from kotonebot.backend import color

from kaa.tasks import R
from kaa.util import paths
from kaa.image_db import ImageDatabase
from kaa.image_db import registry
from kaa.db.skill_card import SkillCard
from kaa.kaa_context import produce_session

DEBUG = False
CARD_OFFSET = (57, 148) # 从字母位置到卡片左上角的偏移量 x, y
CARD_SCALE = 168 / 256 # 原始卡面图像 到 1280x720 截图中卡面图像的缩放比例

logger = logging.getLogger(__name__)

@dataclass
class CardGameObject(GameObject):
    rect: Rect
    res_name: str
    card: SkillCard | None

    _screenshot: MatLike
    _letter_rect: Rect

    @cached_property
    def available(self):
        return color.find(self._screenshot, '#7a7d7d', rect=self._letter_rect) is None
    
    def __repr__(self) -> str:
        return f'CardGameObject(res_name={self.res_name}, card={self.card}, available={self.available}, _screenshot={"<...>" if self._screenshot is not None else "<None>"}, _letter_rect={self._letter_rect})'

class CardImageDatabase(ImageDatabase):
    @override
    def build(self, progress_cb=None):
        """构建时对每张卡片图像进行裁剪预处理。"""
        class PreprocessingSource:
            def __init__(self, source):
                self._source = source
            
            def __iter__(self):
                for key, img in self._source:
                    # 截取从下边缘中点为右下角，
                    # 到 CARD_OFFSET * CARD_SCALE 为左上角的区域
                    h, w, _ = img.shape
                    x2, y2 = w // 2, h  # 右下角
                    x1 = int(x2 - CARD_OFFSET[0] / CARD_SCALE)
                    y1 = int(y2 - CARD_OFFSET[1] / CARD_SCALE)
                    half_img = img[y1:y2, x1:x2]
                    
                    # if DEBUG:
                    #     debug_img = img.copy()
                    #     cv2.rectangle(debug_img, (x1, y1), (x2, y2), (0, 255, 0), 2)
                    #     cv2.imshow('original_with_rect', cv2.resize(debug_img, (0,0), fx=0.5, fy=0.5))
                    #     cv2.imshow('half_img', cv2.resize(half_img, (0,0), fx=2, fy=2))
                    #     cv2.waitKey(0)
                    yield key, half_img
        
        self.source = PreprocessingSource(self.source)
        super().build(progress_cb=progress_cb)

def build_db(
    progress_cb: Callable[[int, int], None] | None = None,
    *,
    source_dir: str | None = None,
    cache_dir: str | None = None,
):
    """构建技能卡图像数据库索引（薄封装，委托注册中心）。

    :param progress_cb: 进度回调 (processed, total)
    :param source_dir: 数据源目录；为 None 时使用活跃游戏数据目录
    :param cache_dir: 索引缓存目录；为 None 时使用默认缓存目录
    """
    registry._build_spec(
        registry.get_spec('skill_cards'),
        source_dir,
        cache_dir,
        progress_cb=progress_cb,
    )


def skill_cards_db() -> ImageDatabase:
    return registry.get_db('skill_cards')


def _show_rects(title: str, img: MatLike, results: list[GameObject] | list[Rect]):
    if not DEBUG:
        return
    debug_img = img.copy()
    for res in results:
        if isinstance(res, Rect):
            x, y, w, h = res.xywh
        else:
            x, y, w, h = res.rect.xywh
        cv2.rectangle(debug_img, (x, y), (x + w, y + h), (0, 255, 0), 2)
    cv2.imshow(title, cv2.resize(debug_img, (0, 0), fx=0.5, fy=0.5))

def _locate_letters(img: MatLike) -> list[Rect]:
    # letters = AnyOf[
    #     R.InProduce.A,
    #     R.InProduce.M,
    #     R.InProduce.T,
    # ].find_all()
    x, y, w, h = R.InProduce.BoxCardLetter.xywh
    img = img[y:y+h, x:x+w]
    results = image.raw().find_all(img, R.InProduce.A.template)
    results += image.raw().find_all(img, R.InProduce.M.template)
    results += image.raw().find_all(img, R.InProduce.T.template)
    # 需要还原为全图坐标
    results2 = []
    for res in results:
        results2.append(Rect(res.rect.x1 + x, res.rect.y1 + y, res.rect.w, res.rect.h))

    _show_rects('letters', img, results2)
    return results2

def _detect_card_upgrade_count(img: MatLike, letter: Rect) -> int:
    """Fast (~0.2 ms) trailing '+' / '++' / '+++' counter on the card's white title bar.

    Walks connected ink components (both dark gray text and H.I.F. cyan custom '+')
    from right to left so internal characters like '十' are never miscounted.
    """
    if img is None or img.ndim != 3:
        return 0
    h_img, w_img = img.shape[:2]
    y1 = max(0, letter.y2 + 4)
    y2 = min(h_img, letter.y2 + 32)
    x1 = max(0, letter.center.x - 84)
    x2 = min(w_img, letter.center.x + 84)
    if y2 - y1 < 10 or x2 - x1 < 20:
        return 0
    strip = img[y1:y2, x1:x2]
    gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
    b, g, r = strip[:, :, 0].astype('int16'), strip[:, :, 1].astype('int16'), strip[:, :, 2].astype('int16')
    cyan_ink = (b > 165) & (g > 110) & (r < 115)
    ink = ((gray < 180) | cyan_ink).astype('uint8')
    n_labels, labels, stats, _ = cv2.connectedComponentsWithStats(ink)
    if n_labels <= 1:
        return 0
    # Order meaningful text components right-to-left by right edge (x + w)
    comps = []
    for lbl in range(1, n_labels):
        cx, cy, cw, ch, area = stats[lbl]
        if area < 12 or cw < 3 or ch < 5:
            continue
        comps.append((cx + cw, lbl, cx, cy, cw, ch, area))
    comps.sort(key=lambda t: t[0], reverse=True)
    plus_count = 0
    for _, lbl, cx, cy, cw, ch, area in comps:
        if 7 <= cw <= 18 and 7 <= ch <= 18 and abs(cw - ch) <= 3:
            sub = (labels[cy:cy + ch, cx:cx + cw] == lbl)
            corners = int(sub[0, 0]) + int(sub[0, -1]) + int(sub[-1, 0]) + int(sub[-1, -1])
            mid_row = float(sub[ch // 2, :].mean())
            mid_col = float(sub[:, cw // 2].mean())
            fill = float(sub.mean())
            if corners == 0 and mid_row >= 0.72 and mid_col >= 0.72 and fill <= 0.65:
                plus_count += 1
                if plus_count >= 3:
                    break
                continue
        break
    return plus_count


def locate_cards(img: MatLike):
    letters = _locate_letters(img)
    # 根据字母的位置，计算出左半边卡面的范围
    # 字母往上 195px，往左 95px
    card_regions = []
    for l in letters:
        x2, y2 = l.center.x, l.top_left.y # x 坐标取中心，y 坐标取上边缘
        x1 = x2 - CARD_OFFSET[0]
        y1 = y2 - CARD_OFFSET[1]
        card_regions.append(Rect.from_xyxy(x1, y1, x2, y2))
    
    _show_rects('cards', img, card_regions)

    # 推断当前培育偶像的 plan_type，避免跨流派误匹配（如 Logic 误匹配到 Anomaly 基础卡）
    active_plan: str | None = None
    try:
        sess = produce_session()
        if sess is not None and sess.idol_card:
            from kaa.db.idol_card import IdolCard
            from kaa.db.sqlite import select
            ic = IdolCard.from_skin_id(sess.idol_card)
            if ic is not None:
                row = select('SELECT planType FROM IdolCard WHERE id = ?', ic.id)
                if row:
                    active_plan = row[0]
    except Exception:
        active_plan = None

    # 根据图像查卡片
    results: list[CardGameObject | None] = []
    for region, letter in zip(card_regions, letters):
        x, y, w, h = region.xywh
        card_img = img[y:y+h, x:x+w]
        result_list = skill_cards_db().query(card_img, k=8, threshold=150)
        available = color.find(img, '#7a7d7d', rect=letter) is None
        upgrade_count = _detect_card_upgrade_count(img, letter)
        picked_result = None
        picked_db_card = None
        for cand in result_list:
            cand_id = cand.key.removesuffix('.png')
            for c in CharacterId:
                cand_id = cand_id.removesuffix('-' + c.value)
            cand_card = SkillCard.from_asset_id(cand_id, upgrade_count=upgrade_count)
            if picked_result is None:
                picked_result = cand
                picked_db_card = cand_card
            if cand_card is None:
                continue
            cand_plan = getattr(cand_card, 'plan_type', None)
            if active_plan is None or cand_plan in (None, 'ProducePlanType_Common', active_plan):
                picked_result = cand
                picked_db_card = cand_card
                break
        if picked_result is not None:
            card = CardGameObject(
                rect=region,
                res_name=picked_result.key,
                card=picked_db_card,
                _screenshot=img,
                _letter_rect=letter,
            )
            results.append(card)
            if card.card is not None:
                logger.info(f'Matched skill card: {card.res_name}({card.card.name}) | dist={picked_result.distance:.2f} available={available}')
            else:
                logger.warning(f'Found skill card {card.res_name} but no database match found.')
        else:
            logger.warning('No matching skill card found.')
            results.append(None)
    results.sort(key=lambda r: r.rect.x1 if r is not None else 1e9)

    # 绘制debug结果
    # 新建一张与原图一样大小的空白图，把卡片完整图像绘制到识别区域上
    if DEBUG:
        preview = img.copy() * 0
        for res in results:
            if res is None:
                continue
            draw_rect = res.rect.copy()
            orig_card_path = os.path.join(paths.resource('skill_cards'), res.res_name)
            orig_card_img = cv2.imread(orig_card_path)
            assert orig_card_img is not None
            orig_card_img = cv2.resize(orig_card_img, None, fx=CARD_SCALE, fy=CARD_SCALE)
            x1, y1 = draw_rect.top_left
            x2, y2 = x1 + orig_card_img.shape[1], y1 + orig_card_img.shape[0]
            preview[y1:y2, x1:x2] = orig_card_img

            x, y, w, h = res.rect.xywh
        cv2.imshow('matched_cards', cv2.resize(preview, (0,0), fx=0.5, fy=0.5))
        cv2.waitKey(1)
    return results


if __name__ == "__main__":
    # sample = cv2.imread('f:/1.png')
    # db = skill_cards_db()
    # result = db.match(sample)
    # print(result)

    skill_cards_db()
    from pprint import pprint
    from time import time
    from kotonebot import device
    while True:
        img = device.screenshot()
        start_time = time()
        cards = locate_cards(img)
        end_time = time()
        print(f'Locate cards took {end_time - start_time:.2f} seconds')
        # pprint(cards)
        cv2.waitKey(0)