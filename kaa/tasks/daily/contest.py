"""竞赛"""
import logging
from gettext import gettext as _

from kotonebot.errors import StopCurrentTask
from kaa.tasks import R
from kaa.config import conf
from kaa.game_ui import WhiteFilter, dialog
from ..actions.scenes import at_home, goto_home
from ..actions.loading import wait_loading_end
from kaa.tasks.common import skip
from kotonebot import device, image, ocr, color, action, task, rect_expand, sleep, contains, Interval
from kotonebot.backend.loop import Loop
from kotonebot.backend.context.context import vars

logger = logging.getLogger(__name__)

@action('前往竞赛页面', screenshot_mode='manual')
def goto_contest() -> bool:
    """
    前置条件：位于首页 \n
    结束状态：位于竞赛界面，且已经点击了各种奖励领取提示

    :return: 是否存在未完成的挑战
    """
    has_ongoing_contest = None
    for _ in Loop():
        if R.Common.ButtonContest.try_click():
            pass
        elif R.Daily.TextRoadToIdol.exists():
            # 已进入竞赛 Tab
            if R.Daily.TextContestLastOngoing.try_click():
                logger.info('Ongoing contest found.')
                has_ongoing_contest = True
            else:
                has_ongoing_contest = False
            # 点击进入竞赛页面
            logger.debug('Clicked on Contest.')
            device.click(R.Daily.PointContest)
            continue

        # 有未完成的挑战
        if has_ongoing_contest is True:
            if R.Daily.ButtonContestChallengeStart.exists():
                logger.info('Challenging.')
                break
        # 新开挑战
        elif has_ongoing_contest is False:
            if R.Daily.ButtonContestRanking.exists():
                logger.info('Now at pick contestant screen.')
                break
            # 跳过奖励领取
            # [resources/jp\daily\screenshot_contest_season_reward.png]
            # [screenshots/contest/acquire2.png]
            device.click(R.Daily.PointDissmissContestReward)
    return has_ongoing_contest

@action('处理竞赛挑战', screenshot_mode='manual')
def handle_challenge() -> bool:
    """

    前置条件：- \n
    结束状态：位于竞赛选择对手界面
    :return: 是否命中任何处理
    """
    # 挑战开始 [screenshots/contest/start1.png]
    if R.Daily.ButtonContestStart.q(threshold=0.75).try_click(): # TODO: 为什么默认阈值找不到？
        logger.debug('Clicked on start button.')

    # 记忆未编成 [screenshots/contest/no_memo.png]
    if R.Daily.TextContestNoMemory.try_click():
        logger.debug('Memory not set.')
        when_no_set = conf().tasks.contest.when_no_set

        match when_no_set:
            case 'skip':
                dialog.expect_no(msg='Closed memory not set dialog.')
                logger.info('Contest skipped due to memory not set (skip mode).')
                raise StopCurrentTask
            case 'auto_set':
                logger.debug('Using auto-compilation.')
                if R.Daily.ButtonContestChallenge.try_click():
                    return True
            case _:
                logger.warning(f'Unknown value for contest.when_no_set: {when_no_set}, fallback to auto.')
                logger.debug('Using auto-compilation silently.')
                if R.Daily.ButtonContestChallenge.try_click():
                    return True

    # 勾选跳过所有
    # [screenshots/contest/contest2.png]
    if R.Common.CheckboxUnchecked.q(colored=True).find():
        logger.debug('Checking skip all.')
        device.click()
        return True

    # 跳过所有
    # [screenshots/contest/contest1.png]
    if image.find(R.Daily.ButtonIconSkip.template, preprocessors=[WhiteFilter()], threshold=0.7):
        logger.debug('Skipping all.')
        device.click()
        return True

    if R.Common.ButtonNextNoIcon.try_click():
        logger.debug('Clicked on next.')

    # 終了 [screenshots/contest/after_contest3.png]
    if R.Common.ButtonEnd.try_click():
        logger.debug('Clicked on end.')
        return True

    # 可能出现的奖励弹窗 [screenshots/contest/after_contest4.png]
    if R.Common.ButtonClose.try_click():
        logger.debug('Clicked on close.')

    return False

# 三个对手的综合力分数 OCR 区域（由上到下依次对应 1、2、3 号对手）
_SCORE_BOXES = (
    R.Daily.Contest.BoxScore1,
    R.Daily.Contest.BoxScore2,
    R.Daily.Contest.BoxScore3,
)


def _read_contestant_scores() -> list[int | None]:
    """OCR 三个对手的综合力分数。

    :return: 由上到下每个对手的分数；识别失败的位置为 None。
    """
    scores: list[int | None] = []
    for i, box in enumerate(_SCORE_BOXES, start=1):
        try:
            numbers = ocr.ocr(rect=box).squash().numbers()
        except Exception:
            logger.warning('Failed to OCR score of contestant #%d.', i, exc_info=True)
            scores.append(None)
            continue
        if not numbers:
            logger.warning('No score recognized for contestant #%d.', i)
            scores.append(None)
        else:
            scores.append(min(numbers))
    return scores


@action('选择对手')
def handle_pick_contestant(has_ongoing_contest: bool = False) -> tuple[bool, bool]:
    """
    选择并挑战

    前置条件：位于竞赛界面 \n
    结束状态：位于竞赛界面

    :param has_ongoing_contest: 是否有中断未完成的挑战
    :return: 二元组。第一个值表示是否命中任何处理。
        第二个值表示是否应该继续挑战，为 False 表示今天挑战次数已经用完了。
    """
    if R.Daily.Contest.TextUsedUp.exists():
        logger.info('No contestant found. Today\'s challenge points used up.')
        return (True, False)

    if R.Daily.ButtonContestRanking.exists() and R.Daily.TextContestOverallStats.exists():
        # 无进行中挑战，说明要选择对手
        if not has_ongoing_contest:
            # 选择对手 [screenshots/contest/main.png]
            logger.debug('Clicking on contestant.')
            contestant_list = R.Daily.TextContestOverallStats.find_all()
            if len(contestant_list) == 0:
                logger.error('No contestant found. This should not be possible.')
                return True, False
            # 按照y坐标从上到下排序对手列表
            contestant_list.sort(key=lambda x: x.rect.y1)
            if len(contestant_list) != 3:
                logger.warning('Cannot find all 3 contestants.')
            # 选择最低分者
            scores = _read_contestant_scores()
            logger.info('Contestant scores: %s.', scores)
            scored = [(score, i) for i, score in enumerate(scores) if score is not None]
            if scored:
                lowest_score, target = min(scored)
                logger.info('Picking up contestant #%d with lowest score %d.', target + 1, lowest_score)
            else:
                # 兜底选择最后一个
                target = len(contestant_list) - 1
                logger.warning('Failed to OCR all contestant scores, fallback to last contestant.')
            target = min(target, len(contestant_list) - 1)
            contestant = contestant_list[target]
            device.click(contestant)
            sleep(2)
            return True, True
    return False, True

@task('竞赛')
def contest():
    logger.info('Contest started.')
    if not at_home():
        goto_home()
    sleep(0.3)
    btn_contest = R.Common.ButtonContest.require()
    notification_dot = rect_expand(btn_contest.rect, top=35, right=35)
    if not color.find('#ff104a', rect=notification_dot):
        logger.info('No action needed.')
        return
    has_ongoing_contest = goto_contest()
    for _ in Loop():
        handled, should_continue = handle_pick_contestant(has_ongoing_contest)
        if not should_continue:
            break
        if not handled:
            handled = handle_challenge()
        if not handled:
            skip()
        has_ongoing_contest = False
    goto_home()
    logger.info('Contest all finished.')

if __name__ == '__main__':
    from kaa.config.store import create_store
    from kaa.main import Kaa
    from kaa.tasks import TASK_CATALOG
    Kaa(create_store()).run((TASK_CATALOG.get('contest'),))
