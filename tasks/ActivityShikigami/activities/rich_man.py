"""大富翁独有棋盘流程。"""

import random
import time

import numpy as np

from module.exception import GameStuckError
from module.logger import logger
from tasks.ActivityShikigami.base_act import ActivityResourceNotEnough
from tasks.DemonEncounter.data.answer import Answer
import tasks.ActivityShikigami.page as pages


RICHMAN_ENTRY_SETTLE_SECONDS = 1.0


class RichManAct:
    def setup_rich_man_pages(self):
        page_act = self.navigator.resolve_page(pages.page_act)
        page_board = self.navigator.resolve_page(pages.page_rich_man)

        def enter_board(task) -> bool:
            logger.info(f'Wait {RICHMAN_ENTRY_SETTLE_SECONDS:.1f}s for RichMan activity overlays')
            time.sleep(RICHMAN_ENTRY_SETTLE_SECONDS)
            if not pages.handle_activity_overlay(task):
                return False
            task.screenshot()
            if task.appear_then_click(task.I_RM_TO_BATTLE_MAIN, interval=0):
                return True
            # 本期绮想之夜：活动主页进关卡页的入口与探索入口同图，旧大富翁入口不存在时点它。
            task.screenshot()
            return task.appear_then_click(task.I_TO_EXPLORATION, interval=0)

        page_act.connect(page_board, enter_board, key='activity->rich_man')

    def run_rich_man(self):
        logger.hr('Start activity: RichMan', 1)
        self.setup_rich_man_pages()
        self.switch_soul_for_from_courtyard('rich_man')
        self.goto_page(pages.page_rich_man)
        # 本期绮想之夜是关卡页（无骰子）：点战斗攒提升，满了自动跳评审挑战页点挑战。
        if self._is_rich_man_stage():
            self._run_rich_man_stage()
            # 关卡模式跑完/失败都停整个活动任务：后续爬塔段入口在本期
            # 活动主页对应安可合战（用户不玩、绝不碰），继续跑会反复
            # 进安可再退出（2026-12-31 05 实跑）。返回 False 让上层
            # 不再执行任务顺序里的其他段。
            logger.warning('RichMan stage mode done, stop activity task, '
                           'do not enter climb/encore segments')
            return False
        common_loadout_required = True
        self._boss_pending = False
        self._boss_wait_exp_reset = False
        self._boss_max_level = False
        self._last_rich_man_throw_count = None

        try:
            while True:
                self.screenshot()
                if self.ui_reward_appear_click():
                    continue
                if self.appear_then_click(self.I_UI_CONFIRM, interval=2):
                    continue

                if not self.appear(self.I_RM_THROW):
                    time.sleep(0.3)
                    continue
                if self._sync_rich_man_team_lock(switch_loadout=common_loadout_required):
                    continue

                if self._boss_should_enter():
                    self._run_rich_man_boss_fight(switch_loadout=common_loadout_required)
                    self._wait_for_stable_throw_before_next_round()
                    common_loadout_required = False
                    self._boss_pending = False
                    self._boss_wait_exp_reset = True
                    continue

                # 全局时间与随机休眠都只在真正开始下一次掷骰子前生效。
                if not self.prepare_next_action('rich_man'):
                    return

                raw_dice_count = self.O_CINQUE_COUNT.ocr_digit(self.device.image)
                dice_count = self._normalize_rich_man_dice_count(raw_dice_count)
                logger.info(f'RichMan dice count before throw: {dice_count}')

                logger.hr('Throw ticket', 3)
                self.device.stuck_record_clear()
                self.device.stuck_record_add('BATTLE_STATUS_S')
                mode = self._throw_until_dice_count_changes(dice_count)
                self.record_action('rich_man')
                if mode == 'throw':
                    self._run_throw_task()
                elif mode == 'rob':
                    self._run_rob_task()
                elif mode == 'fight':
                    self._run_rich_man_fight(switch_loadout=common_loadout_required)
                    common_loadout_required = False
                if mode is not None:
                    self._wait_for_stable_throw_before_next_round()
        except ActivityResourceNotEnough:
            logger.info('RichMan dice exhausted')

    def _is_rich_man_stage(self) -> bool:
        """绮想之夜关卡页/评审挑战页：标题 + 右下战斗或挑战按钮。"""
        self.screenshot()
        if not self.appear(self.I_RM_STAGE_CHECK):
            return False
        return bool(
            self.appear(self.I_RM_STAGE_FIGHT)
            or self.appear(self.I_RM_STAGE_BOSS_TITLE)
            or self.appear(self.I_RM_STAGE_CHALLENGE)
            or self.appear(self.I_RM_STAGE_QUIZ)
            or self.appear(self.I_RM_STAGE_DRAW)
        )

    def _stage_boss_page(self) -> bool:
        return bool(
            self.appear(self.I_RM_STAGE_BOSS_TITLE)
            or self.appear(self.I_RM_STAGE_CHALLENGE)
        )

    def _log_stage_experience(self):
        try:
            level = self.O_RM_STAGE_LEVEL.ocr_digit_counter(self.device.image)
            experience = self.O_RM_STAGE_EXPERIENCE.ocr_digit_counter(self.device.image)
            logger.info(
                f'RichMan stage level {level[0]}/{level[2]}, '
                f'experience {experience[0]}/{experience[2]}'
            )
        except Exception as e:
            logger.warning(f'RichMan stage experience OCR failed: {e}')

    def _run_rich_man_stage(self):
        """绮想之夜关卡循环：战斗攒提升，提升满自动跳评审挑战页打 boss。

        停止条件：行动次数/时间上限、按钮连续 5 轮找不到（门票不足或页面
        消失）、点按钮后 10 秒进不了战斗（多为门票不足弹窗，取消后退出）。
        普通战斗与 boss 挑战都计入 rich_man 行动次数。
        """
        logger.hr('RichMan stage (绮想之夜)', 2)
        common_loadout_required = True
        miss = 0
        while True:
            if self.time_limit_reached():
                return
            self.screenshot()
            if self.ui_reward_appear_click():
                continue
            if self.appear(self.I_RM_STAGE_DRAW):
                miss = 0
                if not self.prepare_next_action('rich_man'):
                    return
                if not self._run_stage_draw():
                    return
                self.record_action('rich_man')
                continue
            if self.appear(self.I_RM_STAGE_QUIZ):
                miss = 0
                if not self.prepare_next_action('rich_man'):
                    return
                if not self._run_stage_quiz():
                    return
                self.record_action('rich_man')
                continue
            boss = self._stage_boss_page()
            button = self.I_RM_STAGE_CHALLENGE if boss else self.I_RM_STAGE_FIGHT
            if not self.appear(button):
                miss += 1
                # 评审挑战打完升级后下一节点出现有延迟，5 轮约 5 秒
                # 会误判退出（2026-12-31 05 实跑），放宽到 15 轮。
                if miss >= 15:
                    logger.info(
                        'RichMan stage button missing 15 rounds, '
                        'ticket exhausted or page gone, stop'
                    )
                    return
                time.sleep(1)
                continue
            miss = 0
            if not self.prepare_next_action('rich_man'):
                return
            if not boss:
                # 角色自动跑位约 1 秒，到位后再点，避免点早了无效。
                time.sleep(1)
                self.screenshot()
                # 等跑位期间提升满可能自动跳评审挑战页，状态变了就重判。
                if (self._stage_boss_page() or self.appear(self.I_RM_STAGE_QUIZ)
                        or self.appear(self.I_RM_STAGE_DRAW)
                        or not self.appear(self.I_RM_STAGE_FIGHT)):
                    continue
            self._log_stage_experience()
            logger.hr('RichMan stage boss challenge' if boss else 'RichMan stage fight', 3)
            self.device.stuck_record_clear()
            self.device.stuck_record_add('BATTLE_STATUS_S')
            self.click(button, interval=1)
            if not self._wait_stage_battle_start(timeout=10):
                self.screenshot()
                self.appear_then_click(self.I_UI_CANCEL, interval=1)
                logger.info(
                    'RichMan stage battle did not start, '
                    'likely ticket not enough, stop'
                )
                return
            self.record_action('rich_man')
            source = self.battle_config('rich_man')
            battle = source.copy(update={
                'lock_team_enable': False,
                'preset_enable': source.preset_enable and common_loadout_required,
                'continuous_battle': False,
                'max_continuous': 0,
            })
            self.run_general_battle(
                battle,
                battle_key='rich_man_stage_boss' if boss else 'rich_man_stage',
                exit_matcher=lambda: (
                    (self.appear(self.I_RM_STAGE_FIGHT)
                     or self.appear(self.I_RM_STAGE_BOSS_TITLE)
                     or self.appear(self.I_RM_STAGE_CHALLENGE))
                    and not self.appear(self.I_SHIKIGAMI_HELP)
                    and not self.appear(self.I_UI_REWARD)
                ),
            )
            common_loadout_required = False

    def _run_stage_quiz(self) -> bool:
        """事件页答题：趣味问答二选一，题库复用逢魔 Answer。

        点「答题」进问答页，OCR 题目与两选项查题库，点选项后点
        「确认答案」，等回到关卡/挑战/事件页。任一步超时返回 False
        让上层停下，不反复乱点。
        """
        logger.hr('RichMan stage quiz', 3)
        self.click(self.I_RM_STAGE_QUIZ, interval=1)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_RM_STAGE_QUIZ_TITLE) or self.appear(self.I_RM_STAGE_QUIZ_CONFIRM):
                break
            time.sleep(0.5)
        else:
            logger.warning('RichMan stage quiz page did not appear in 10s, stop')
            return False
        question = self.O_RM_STAGE_QUIZ_QUESTION.detect_text(self.device.image)
        question = question.replace('?', '').replace('？', '')
        option_1 = self.O_RM_STAGE_QUIZ_OPTION_1.detect_text(self.device.image)
        option_2 = self.O_RM_STAGE_QUIZ_OPTION_2.detect_text(self.device.image)
        index = Answer().answer_one(question=question, options=[option_1, option_2])
        known_answer = index in (1, 2)
        if not known_answer:
            index = random.choice([1, 2])
            logger.warning(f'No matching quiz answer found, randomly choose option {index}')
        logger.info(f'Quiz question: {question}, options: {[option_1, option_2]}, answer: {index}')
        # 硬规矩（用户多次强调）：选完答案必须点「确认答案」完成事件；
        # 答题页内绝不点右上角关闭；认不到确认按钮就停下，绝不点
        # 关闭退出。离开确认弹窗若出现点「取消」回答题页继续。
        for attempt in range(3):
            self.click(
                self.C_RM_STAGE_QUIZ_OPTION_1 if index == 1 else self.C_RM_STAGE_QUIZ_OPTION_2,
                interval=1,
            )
            # 等选中状态生效再点确认，实跑中选完 0.13 秒就点确认且
            # 点在按钮右端尖角（x639）未生效，事件悬着没完成。
            time.sleep(0.8)
            self.screenshot()
            if self._quiz_leave_popup_cancel():
                continue
            if not self.appear(self.I_RM_STAGE_QUIZ_CONFIRM):
                logger.warning('RichMan stage quiz confirm button not found, stop')
                return False
            # 只点确认按钮中心小区域，不用整图 roi 随机点。
            self.click(self.C_RM_STAGE_QUIZ_CONFIRM, interval=1)
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                self.screenshot()
                if self._quiz_leave_popup_cancel():
                    break
                if self.ui_reward_appear_click():
                    continue
                if (self.appear(self.I_RM_STAGE_FIGHT) or self.appear(self.I_RM_STAGE_CHALLENGE)
                        or self.appear(self.I_RM_STAGE_QUIZ)
                        or self.appear(self.I_RM_STAGE_DRAW)):
                    return True
                time.sleep(0.5)
            logger.warning(
                f'RichMan stage quiz confirm attempt {attempt + 1}/3 '
                'did not finish event, retry select+confirm'
            )
            # 题库没匹配随机选的，确认后没完成多半是选错了，
            # 下一次重试换另一个选项（二选一轮换）；题库匹配到的
            # 正确答案不换，避免把对的换成错的。
            if not known_answer:
                index = 3 - index
                logger.warning(f'Quiz retry switch to option {index}')
        logger.warning('RichMan stage quiz failed after 3 confirm attempts, stop')
        return False

    def _quiz_leave_popup_cancel(self) -> bool:
        """离开事件确认弹窗出现时点「取消」回答题页，绝不点确定离开。"""
        if self.appear(self.I_UI_CANCEL) and self.appear(self.I_UI_CONFIRM) \
                and self.appear(self.I_RM_STAGE_QUIZ_TITLE):
            logger.warning('Quiz leave popup appeared, click cancel to stay')
            self.click(self.I_UI_CANCEL, interval=1)
            time.sleep(0.8)
            self.screenshot()
            return True
        return False

    def _run_stage_draw(self) -> bool:
        """事件页绘制：优先开右下「自动」让游戏自己过，过了再关掉。

        用户方案（2026-12-30）：遇到绘制事件开自动，过了再关，比自己
        描线稳。自动开关只有「关」状态截图（自动文字前灰色勾玉小圈），开状态靠关
        模板消失判断，关回靠关模板恢复判断。开自动后等绘制按钮消失
        且下一节点（战斗/答题/挑战/新绘制）出现。自动开不起来或超时
        直接返回 False 停下报告，绝不退回手动描线（2026-12-31 05 实跑：
        战斗结算后 0.2 秒单次检测，开关还没渲染就误判没找到，走描线
        点击过多报错；所以找开关必须轮询等页面稳定）。
        """
        logger.hr('RichMan stage draw via auto', 3)
        # 等关卡页稳定：战斗结算/跑位期间右下开关可能还没渲染，
        # 轮询最多 15 秒找自动关模板，找到才点。
        deadline = time.monotonic() + 15
        while True:
            self.screenshot()
            if self.ui_reward_appear_click():
                continue
            if self._stage_auto_is_on():
                logger.info('RichMan stage auto already on')
                break
            if self.appear(self.I_RM_STAGE_AUTO_OFF):
                self.click(self.C_RM_STAGE_AUTO, interval=1)
                break
            if time.monotonic() >= deadline:
                self._stage_auto_evidence('not found in 15s')
                return False
            time.sleep(0.5)
        # 等开状态生效（勾玉小圈亮起），最多 5 秒；没亮就再点一次。
        for attempt in (1, 2):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                time.sleep(0.5)
                self.screenshot()
                if self._stage_auto_is_on():
                    break
            else:
                if attempt == 1:
                    logger.warning('RichMan stage auto still off, click again')
                    self.click(self.C_RM_STAGE_AUTO, interval=1)
                    continue
                self._stage_auto_evidence('did not turn on')
                return False
            break
        logger.info('RichMan stage auto on, waiting for draw event to pass')
        passed = False
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            self.screenshot()
            if self.ui_reward_appear_click():
                continue
            if not self.appear(self.I_RM_STAGE_DRAW) and (
                    self.appear(self.I_RM_STAGE_FIGHT)
                    or self.appear(self.I_RM_STAGE_QUIZ)
                    or self.appear(self.I_RM_STAGE_CHALLENGE)
                    or self._stage_boss_page()):
                passed = True
                break
            time.sleep(2)
        # 无论过没过都先关自动，关不掉停下报告。
        if not self._stage_auto_off():
            logger.warning('RichMan stage auto could not be turned off, stop')
            return False
        if not passed:
            logger.warning('RichMan stage draw auto timeout, stop')
            return False
        logger.info('RichMan stage draw event passed via auto, auto off')
        return True

    def _stage_auto_stats(self):
        """勾玉小圈中心区域亮度统计：(均值, 亮像素占比) 或 None。"""
        image = getattr(self.device, 'image', None)
        if image is None:
            return None
        crop = image[660:690, 900:930]
        if crop.size == 0:
            return None
        gray = crop.mean(axis=2) if crop.ndim == 3 else crop
        return float(gray.mean()), float((gray > 150).mean())

    def _stage_auto_is_on(self) -> bool:
        """自动开状态：勾玉小圈亮蓝色。用户 2026-12-31 真图实测：
        关状态均值 78.0、亮占比 0.061；开状态均值 102.7、亮占比
        0.209。阈值取中间：均值>90 且亮占比>0.12 判开（旧阈值
        均值>110 真图开状态也过不了，已废弃）。"""
        stats = self._stage_auto_stats()
        if stats is None:
            return False
        mean, bright = stats
        return bool(mean > 90 and bright > 0.12)

    def _stage_auto_evidence(self, reason: str) -> None:
        """找不到/开不起自动开关时留证据：存当时截图，日志打印
        亮度均值、亮占比、关模板最高匹配分，下次直接看数不猜。"""
        stats = self._stage_auto_stats()
        mean, bright = stats if stats else (float('nan'), float('nan'))
        score = float('nan')
        try:
            import cv2
            image = getattr(self.device, 'image', None)
            template = self.I_RM_STAGE_AUTO_OFF.image
            if image is not None and template is not None:
                x, y, w, h = self.I_RM_STAGE_AUTO_OFF.roi_back
                roi = image[y:y + h, x:x + w]
                roi_gray = roi.mean(axis=2) if roi.ndim == 3 else roi
                tpl_gray = template.mean(axis=2) if template.ndim == 3 else template
                result = cv2.matchTemplate(
                    roi_gray.astype('float32'), tpl_gray.astype('float32'),
                    cv2.TM_CCOEFF_NORMED)
                score = float(result.max())
        except Exception as e:
            logger.warning(f'RichMan stage auto evidence score failed: {e}')
        saved = False
        try:
            saved = bool(self.device.save_screenshot(
                genre='richman_auto_not_found', interval=0))
        except Exception as e:
            logger.warning(f'RichMan stage auto evidence save failed: {e}')
        logger.warning(
            f'RichMan stage auto switch {reason}, stop; '
            f'brightness mean={mean:.1f} bright_ratio={bright:.3f} '
            f'auto_off_template_max={score:.3f} screenshot_saved={saved} '
            f'(log/screenshots/)'
        )

    def _stage_auto_off(self) -> bool:
        """关自动并验证关模板恢复；已是关状态直接 True。"""
        for _ in range(3):
            self.screenshot()
            if self.appear(self.I_RM_STAGE_AUTO_OFF):
                return True
            self.click(self.C_RM_STAGE_AUTO, interval=1)
            time.sleep(1)
        self.screenshot()
        return bool(self.appear(self.I_RM_STAGE_AUTO_OFF))

    def _run_stage_draw_manual(self) -> bool:
        """事件页绘制符文备选：沿虚线描一遍后点「完成」。

        图案可能随事件/等级变化，不写死坐标：从当前画面提取深色虚线
        像素，网格采样后按最近邻串成轨迹，跳变处分笔，简化后逐段
        press_and_drag（桌面 window_message 与 MuMu 通道都支持）。
        描完点完成等回关卡页；没回去则清空重试一次，再失败返回
        False 让上层停下，不无限重试、不乱点。
        """
        logger.hr('RichMan stage draw rune', 3)
        self.click(self.I_RM_STAGE_DRAW, interval=1)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            self.screenshot()
            if self.appear(self.I_RM_STAGE_DRAW_TITLE) or self.appear(self.I_RM_STAGE_DRAW_FINISH):
                break
            time.sleep(0.5)
        else:
            logger.warning('RichMan stage draw page did not appear in 10s, stop')
            return False
        for attempt in (1, 2):
            self.screenshot()
            strokes = self._extract_draw_strokes(self.device.image)
            segments = sum(len(stroke) - 1 for stroke in strokes)
            logger.info(
                f'RichMan stage draw attempt {attempt}: '
                f'{len(strokes)} strokes, {segments} segments'
            )
            if segments < 5 or segments > 60:
                logger.warning(
                    f'RichMan stage draw segments {segments} out of range, stop'
                )
                return False
            self.device.stuck_record_clear()
            self.device.click_record_clear()
            done = 0
            for stroke in strokes:
                for p1, p2 in zip(stroke, stroke[1:]):
                    self.device.press_and_drag(
                        p1, p2, hold_duration=0.03, swipe_duration=0.18,
                        point_random=(0, 0, 0, 0), name='RM_STAGE_DRAW_DRAG',
                    )
                    done += 1
                    # 描线段数多，每 8 段清点击记录，防点击过多误报
                    # （2026-12-31 05 实跑 8 段就触发 TooManyClick）。
                    if done % 8 == 0:
                        self.device.click_record_clear()
            self.screenshot()
            if not self.appear_then_click(self.I_RM_STAGE_DRAW_FINISH, interval=1):
                logger.warning('RichMan stage draw finish button not found, stop')
                return False
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                self.screenshot()
                if self.ui_reward_appear_click():
                    continue
                if (self.appear(self.I_RM_STAGE_FIGHT) or self.appear(self.I_RM_STAGE_CHALLENGE)
                        or self.appear(self.I_RM_STAGE_QUIZ)
                        or self.appear(self.I_RM_STAGE_DRAW)):
                    return True
                time.sleep(0.5)
            if attempt == 1 and self.appear_then_click(self.I_RM_STAGE_DRAW_CLEAR, interval=1):
                logger.warning('RichMan stage draw not accepted, clear and retry once')
                time.sleep(1)
                continue
            logger.warning('RichMan stage draw did not return to stage page, stop')
            return False
        return False

    @staticmethod
    def _extract_draw_strokes(image) -> list:
        """从绘制页截图提取虚线轨迹，返回简化后的多笔点列（1280x720 坐标）。

        面板内区 x350-950/y180-630（避开顶部说明文字与右侧按钮），
        深色像素（灰度<110）按 8px 网格采样，最近邻串链，跳变>40px
        分笔，Douglas-Peucker 容差 8 简化。离线用用户兔子图案截图
        验证：204 个网格点，主轨迹+蝴蝶结两笔为主，简化约 42 段。
        """
        gray = np.asarray(image, dtype=np.float32).mean(axis=2)
        roi = gray[180:630, 350:950]
        mask = roi < 110
        points = []
        for gy in range(0, roi.shape[0], 8):
            for gx in range(0, roi.shape[1], 8):
                if mask[gy:gy + 8, gx:gx + 8].sum() >= 3:
                    points.append((gx + 354, gy + 184))
        if len(points) < 10:
            return []
        remaining = points[:]
        chain = [remaining.pop(0)]
        while remaining:
            lx, ly = chain[-1]
            index = min(
                range(len(remaining)),
                key=lambda i: (remaining[i][0] - lx) ** 2 + (remaining[i][1] - ly) ** 2,
            )
            chain.append(remaining.pop(index))
        strokes, current = [], [chain[0]]
        for prev, point in zip(chain, chain[1:]):
            if np.hypot(point[0] - prev[0], point[1] - prev[1]) > 40:
                strokes.append(current)
                current = []
            current.append(point)
        strokes.append(current)
        simplified = []
        for stroke in strokes:
            if len(stroke) < 3:
                continue
            simplified.append(RichManAct._simplify_stroke(stroke, tolerance=8))
        return [stroke for stroke in simplified if len(stroke) >= 2]

    @staticmethod
    def _simplify_stroke(points, tolerance):
        if len(points) < 3:
            return points
        start = np.array(points[0], dtype=float)
        end = np.array(points[-1], dtype=float)
        distances = np.abs(np.cross(end - start, np.array(points, dtype=float) - start))
        distances = distances / (np.linalg.norm(end - start) + 1e-9)
        index = int(np.argmax(distances))
        if distances[index] <= tolerance:
            return [points[0], points[-1]]
        return (RichManAct._simplify_stroke(points[:index + 1], tolerance)[:-1]
                + RichManAct._simplify_stroke(points[index:], tolerance))

    def _wait_stage_battle_start(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.screenshot()
            if self.is_in_battle(False):
                return True
            time.sleep(0.5)
        return False

    def _normalize_rich_man_dice_count(self, raw_count: int) -> int:
        """结合上一次成功投掷前的数量，修正本轮为零的 OCR 结果。"""
        if raw_count > 0:
            return raw_count

        previous_count = self._last_rich_man_throw_count
        if previous_count is None:
            logger.info('RichMan dice count is 0 on entry; stop throwing')
            raise ActivityResourceNotEnough
        if previous_count <= 1:
            logger.info(
                f'RichMan previous throw count was {previous_count}, '
                'current count is 0; dice exhausted'
            )
            raise ActivityResourceNotEnough

        corrected_count = previous_count - 1
        logger.warning(
            f'RichMan dice OCR returned 0 after previous throw count '
            f'{previous_count}; correct current count to {corrected_count}'
        )
        return corrected_count

    def _read_level_experience(self) -> tuple[int, int] | None:
        current, _, total = self.O_LEVEL_EXPERIENCE.ocr_digit_counter(self.device.image)
        if total <= 0:
            logger.warning(f'Invalid RichMan level experience OCR: {current}/{total}')
            return None
        logger.info(f'RichMan level experience: {current}/{total}')
        return current, total

    def _boss_level_is_max(self) -> bool:
        if self._boss_max_level:
            return True
        current, _, total = self.O_LEVEL.ocr_digit_counter(self.device.image)
        logger.info(f'RichMan level: {current}/{total}')
        if current == 10 and total == 10:
            logger.info('RichMan max level reached, disable subsequent boss challenges')
            self._boss_max_level = True
            self._boss_pending = False
            self._boss_wait_exp_reset = False
            return True
        return False

    def _confirm_boss_experience_overflow(self) -> bool:
        first = self._read_level_experience()
        if first is None or first[0] <= first[1]:
            return False
        time.sleep(0.3)
        self.screenshot()
        second = self._read_level_experience()
        if second != first:
            logger.warning(f'RichMan boss experience confirmation mismatch: {first} -> {second}')
            return False
        logger.info(f'RichMan boss challenge pending at experience {first[0]}/{first[1]}')
        return True

    def _boss_anchor_appear(self) -> bool:
        return self.appear(self.I_RM_FITGHT_ANCHOR)

    def _boss_should_enter(self) -> bool:
        if self._boss_level_is_max():
            return False
        if self._boss_wait_exp_reset:
            experience = self._read_level_experience()
            if experience is not None and experience[0] <= experience[1]:
                logger.info('RichMan boss experience reset confirmed')
                self._boss_wait_exp_reset = False
            return False
        if not self._boss_pending:
            self._boss_pending = self._confirm_boss_experience_overflow()
        if not self._boss_pending:
            return False
        if self._boss_anchor_appear():
            logger.info(f'RichMan boss anchor found at {self.I_RM_FITGHT_ANCHOR.roi_front}')
            return True
        logger.info('RichMan boss pending, anchor is outside its roi_back or not visible')
        return False

    def _throw_until_dice_count_changes(
            self, previous_count: int
    ) -> str | None:
        """点击投掷直到数字变化，再限时识别投掷后的三种分支。"""
        attempt = 0
        while True:
            self.screenshot()
            if self.appear(self.I_CINQUE_NOT_ENOUGH):
                logger.warning('RichMan dice not enough prompt appeared')
                self.click(self.C_RM_RANDOM_CLOSE_SAFE_MAIN, interval=1)
                self.device.click_record_clear()
                raise ActivityResourceNotEnough

            current_count = self.O_CINQUE_COUNT.ocr_digit(self.device.image)
            if current_count != previous_count:
                logger.info(
                    f'RichMan dice count changed: '
                    f'{previous_count} -> {current_count}; throw succeeded'
                )
                self._last_rich_man_throw_count = previous_count
                self.device.click_record_clear()
                mode_timeout = 8.0
                logger.info(
                    f'Wait up to {mode_timeout:.2f}s for RichMan mode'
                )
                return self._wait_for_mode_after_throw(
                    timeout=mode_timeout
                )

            if self.appear_then_click(self.I_RM_THROW, interval=2):
                attempt += 1
                logger.info(
                    f'RichMan dice count unchanged at {previous_count}; '
                    f'click throw: attempt={attempt}'
                )
            time.sleep(0.3)

    def _detect_richman_mode(self) -> str | None:
        if self.appear(self.I_RM_MODE_THROW):
            return 'throw'
        if self.appear(self.I_RM_MODE_ROB):
            return 'rob'
        if self.appear(self.I_RM_MODE_FIGHT):
            return 'fight'
        return None

    def _wait_for_mode_after_throw(self, timeout: float) -> str | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.screenshot()
            mode = self._detect_richman_mode()
            if mode is not None:
                logger.info(f'RichMan mode detected after throw: {mode}')
                return mode
            time.sleep(0.2)
        logger.info(
            f'RichMan mode not detected within {timeout:.1f}s; '
            'possibly reward tile, continue to next throw cycle'
        )
        return None

    def _run_throw_task(self):
        logger.hr('RichMan throw task', 3)
        deadline = time.monotonic() + 20.0
        attempt = 0
        while True:
            if time.monotonic() >= deadline:
                raise GameStuckError('RichMan throw mode timed out after 20 seconds')
            self.screenshot()
            if self.appear(self.I_RM_THROW):
                logger.info(f'RichMan throw task finished after {attempt} attempt(s)')
                return
            if self.appear(self.I_RM_MODE_THROW) and \
                    self.appear_then_click(self.I_RM_THROW_FIGHT, interval=1):
                attempt += 1
                continue
            if self.ui_reward_appear_click():
                continue
            if self.appear_then_click(self.I_UI_CONFIRM, interval=1) or \
                    self.appear_then_click(self.I_UI_CONFIRM_SAMLL, interval=1):
                continue
            time.sleep(0.5)

    def _run_rob_task(self):
        logger.hr('RichMan rob task', 3)
        choices = [
            self.C_RM_ROB_CHOICE_1,
            self.C_RM_ROB_CHOICE_2,
            self.C_RM_ROB_CHOICE_3,
            self.C_RM_ROB_CHOICE_4,
        ]
        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            choice = random.choice(choices)
            logger.info(
                f'RichMan rob choice: {choice.name}, '
                f'attempt={attempt}/{max_attempts}'
            )
            self.click(choice)

            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                self.screenshot()
                if self.appear(self.I_RM_THROW):
                    logger.info(
                        f'RichMan rob task finished: '
                        f'attempt={attempt}/{max_attempts}'
                    )
                    return
                time.sleep(0.3)

            self.screenshot()
            if self.appear(self.I_RM_MODE_ROB):
                if attempt < max_attempts:
                    logger.warning(
                        'RichMan rob choice timed out and rob mode is '
                        f'still active; retry attempt={attempt + 1}/'
                        f'{max_attempts}'
                    )
                    continue
                raise GameStuckError(
                    'RichMan rob mode remained active after 3 attempts'
                )

            raise GameStuckError(
                'RichMan rob mode timed out before returning to throw main'
            )

    def _run_rich_man_fight(self, switch_loadout: bool):
        logger.hr('RichMan fight task', 3)
        source = self.battle_config('rich_man')
        battle = source.copy(update={
            'lock_team_enable': False,
            'preset_enable': source.preset_enable and switch_loadout,
            'continuous_battle': False,
            'max_continuous': 0,
        })
        self._click_rich_man_challenge(self.I_RM_MODE_FIGHT, mode='normal')
        self.run_general_battle(
            battle,
            battle_key=f'rich_man_fight_{self.action_count["rich_man"]}',
            exit_matcher=self.I_RM_THROW,
        )

    def _run_rich_man_boss_fight(self, switch_loadout: bool):
        logger.hr('RichMan boss fight task', 3)
        self._enter_boss_fight_by_anchor()
        source = self.battle_config('rich_man')
        battle = source.copy(update={
            'lock_team_enable': False,
            'preset_enable': source.preset_enable and switch_loadout,
            'continuous_battle': False,
            'max_continuous': 0,
        })
        self._click_rich_man_challenge(self.I_RM_MODE_FIGHT_BOSS, mode='boss')
        self.run_general_battle(
            battle,
            battle_key=f'rich_man_boss_{time.monotonic_ns()}',
            exit_matcher=self.I_RM_THROW,
        )
        self._close_boss_level_up()

    def _close_boss_level_up(self):
        level_up_seen = False
        while True:
            self.screenshot()
            if self.appear(self.I_LEVEL_UP):
                level_up_seen = True
                self.click(self.C_RM_RANDOM_CLOSE_SAFE, interval=1)
                continue
            if level_up_seen:
                return
            time.sleep(0.3)

    def _enter_boss_fight_by_anchor(self):
        for attempt in range(1, 3):
            self.screenshot()
            if self.appear(self.I_RM_MODE_FIGHT_BOSS):
                return
            if not self._boss_anchor_appear():
                time.sleep(0.3)
                continue
            x, y, width, height = self.I_RM_FITGHT_ANCHOR.roi_front
            click_x = max(0, min(1279, x + width // 2))
            click_y = max(0, min(719, y + height // 2 - 70))
            self.device.click(x=click_x, y=click_y, control_name='rm_boss_fight_dynamic_enter')
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                self.screenshot()
                if self.appear(self.I_RM_MODE_FIGHT_BOSS):
                    return
                time.sleep(0.3)
        raise GameStuckError('RichMan boss entry failed after 2 dynamic click attempts')

    def _click_rich_man_challenge(self, challenge_button, mode: str):
        self.screenshot()
        if self.appear_then_click(challenge_button):
            logger.info(f'Click RichMan {mode} fight challenge')
        else:
            logger.warning(f'RichMan {mode} fight challenge button not found')

    def _sync_rich_man_team_lock(self, switch_loadout: bool) -> bool:
        conf = self.battle_config('rich_man')
        should_lock = conf.lock_team_enable and not (conf.preset_enable and switch_loadout)
        self.screenshot()
        if should_lock:
            if self.appear(self.I_RM_MAIN_LOCK):
                return False
            if self.appear(self.I_RM_MAIN_UNLOCK):
                self.ui_click(self.I_RM_MAIN_UNLOCK, stop=self.I_RM_MAIN_LOCK, interval=1)
                return True
        else:
            if self.appear(self.I_RM_MAIN_UNLOCK):
                return False
            if self.appear(self.I_RM_MAIN_LOCK):
                self.ui_click(self.I_RM_MAIN_LOCK, stop=self.I_RM_MAIN_UNLOCK, interval=1)
                return True
        logger.warning('RichMan main team lock status not detected')
        return False

    def _wait_for_stable_throw_before_next_round(self):
        """连续确认投掷键稳定出现，并随机停顿后才允许下一轮投掷。"""
        stable_count = 0
        while True:
            self.screenshot()
            if self.appear(self.I_RM_THROW):
                stable_count += 1
                if stable_count >= 2:
                    delay = random.uniform(0.5, 1.5)
                    logger.info(
                        f'RichMan throw button stable; wait {delay:.2f}s '
                        'before next throw cycle'
                    )
                    time.sleep(delay)
                    return
                time.sleep(0.3)
                continue
            stable_count = 0
            if self.ui_reward_appear_click():
                continue
            if self.appear_then_click(self.I_UI_CONFIRM, interval=1) or \
                    self.appear_then_click(self.I_UI_CONFIRM_SAMLL, interval=1):
                continue
            time.sleep(0.5)
