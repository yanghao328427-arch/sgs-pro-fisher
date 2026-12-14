# -*- coding: utf-8 -*-
"""钓鱼流程。

每一竿：开始钓鱼 / 再钓一次 → 抛竿 → 视觉提竿 → 预测式张力控制遛鱼 → 识别结算。
张力上限按每竿结果自动微调（tension.AdaptiveCeiling），学到的参数写在 settings['adaptive'] 里，
由界面保存到配置文件，下次启动沿用。
"""
import time
from statistics import median

# oclock.Event 在 2~3ms 的等待中忙等，长期占用 GIL，阻塞解码与 OpenCV 识别。
from threading import Event

from control import Direction, MuMuController
from hook import HookTracker, estimate_stop_y
from result import ResultDetector
from tension import AdaptiveCeiling, TensionController


class _PreciseTimer:
    """短等待（<=20ms）走 time.sleep 保持 Windows 高精度调度并释放 GIL；长等待走 Event 支持 stop() 立刻唤醒。"""

    def __init__(self):
        self._ev = Event()

    def wait(self, timeout=None):
        if timeout is None or timeout > 0.02:
            return self._ev.wait(timeout)
        if self._ev.is_set():
            return True
        if timeout > 0:
            time.sleep(timeout)
        return self._ev.is_set()

    def set(self):
        self._ev.set()

    def clear(self):
        self._ev.clear()

    def is_set(self):
        return self._ev.is_set()


def reset_cache(config, work):
    """清除缓存：连点三次返回退出钓鱼界面，再从百市闲趣重新进入"""
    work.click(config['back'])
    time.sleep(2)
    work.click(config['back'])
    time.sleep(2)
    work.click(config['back'])
    time.sleep(2)
    work.click(config['bai_shi'])
    time.sleep(2)
    work.click(config['click'])
    time.sleep(1)


def zhuchou(config, work):
    """竹筹兑换流程"""
    work.click(config['back'])
    time.sleep(2)
    work.click(config['cm'])
    time.sleep(2)
    work.click(config['cm_good'])
    time.sleep(2)
    work.click(config['cm_bamboo'])
    time.sleep(2)
    work.click(config['cm_bamboo_add'])
    time.sleep(2)
    work.click(config['cm_bamboo_purchase'])
    time.sleep(2)
    work.click(config['cm_bamboo_purchase_confirm'])
    time.sleep(2)
    work.click(config['back'])
    time.sleep(1)


class FishingRunner:
    """一次「开始钓鱼」到结束的完整流程。stop() 可随时请求停止。"""

    MAX_FIGHT = 120          # 单竿遛鱼最长秒数
    DEFAULT_HOOK_LATENCY = 0.095  # 提竿点击到指针停住的实测延迟（约 0.08~0.10s，不与张力条刷新延迟混用）

    def __init__(self, settings, client, fish, log=print, on_cast_end=None, max_casts=None):
        self.settings = settings
        self.fish = fish
        self.work = MuMuController(client, settings)
        self.log = log
        self.on_cast_end = on_cast_end      # 每竿结束回调 on_cast_end(stats_dict)
        self.max_casts = max_casts
        self.timer = _PreciseTimer()
        self.running = True
        self.phase = ('idle', '未开始')      # (阶段键, 中文说明)，供界面显示当前步骤
        self.drag_distance = settings['region'][0] // 10
        self.results = ResultDetector(*settings['region'])

        adaptive = settings.get('adaptive') or {}
        self.auto = bool(settings.get('auto_tune', True))
        nominal = float(settings.get('progress_tracking', 0.85))
        self.tuner = AdaptiveCeiling(nominal, adaptive.get('ceiling') if self.auto else None)
        if not self.auto:
            self.tuner.ceiling = self.tuner.nominal
        self.ctl = TensionController(ceiling=self.tuner.ceiling)
        if adaptive:
            self.ctl.load_model(adaptive)
        base_lat = float(getattr(client, 'default_hook_latency', self.DEFAULT_HOOK_LATENCY))
        # 旧版本的延迟含全屏复核耗时且可能被单次离群值带偏，只迁移张力模型。
        self._hook_history = []
        if self.auto:
            if adaptive.get('hook_rev') == 2 and 'hook_lat' in adaptive:
                base_lat = max(0.02, min(0.28, float(adaptive['hook_lat'])))
            elif getattr(client, 'backend', '') == 'scrcpy':
                base_lat = 0.115
        self.ctl.fast_ramp = bool(settings.get('fast_ramp', True))
        self.hook_base_latency = base_lat
        self.hook_latency = self._effective_hook_latency()
        self._last_hook_ctx = None
        self.hook_stats = {}

    def _effective_hook_latency(self):
        offset_s = float(self.settings.get('hook_offset_ms', 0)) / 1000.0
        return max(0.01, min(0.35, self.hook_base_latency + offset_s))

    def stop(self):
        self.running = False
        if hasattr(self.timer, 'set'):
            self.timer.set()

    def _phase(self, key, text):
        self.phase = (key, text)

    # ---------- 小工具 ----------
    def _frame(self):
        with self.fish.image_lock:
            return self.fish.image

    def _stream_dead(self):
        """检测视频流是否已断开或停更超过 12 秒，防止长时挂机对着冻结旧帧盲点。"""
        ctl = self.work._controller
        if hasattr(ctl, 'alive') and ctl.alive is False:
            return True
        ft = self.fish.frame_time
        if ft > 0 and (time.perf_counter() - ft) > 12.0:
            return True
        return False

    # ---------- 流程 ----------
    def run(self):
        """主循环。返回结束原因：'stopped' / 'max_casts' / 'no_fish' / 'no_bait' / 'disconnected'"""
        s, fish = self.settings, self.fish
        casts, fish_count, no_fish_rounds = 0, 0, 0
        while self.running:
            if self._stream_dead():
                self.log('模拟器视频流已断开或长时间停更，已自动安全停止')
                return 'disconnected'
            if self.max_casts is not None and casts >= self.max_casts:
                return 'max_casts'
            if s['clear_cache_switch'] and fish_count >= s['clear_cache']:
                fish_count = 0
                self.log('清除缓存：退出钓鱼界面重新进入')
                reset_cache(s, self.work)
            casts += 1
            self.hook_stats = {}
            self._last_hook_ctx = None
            self._unknown_frame = None
            self.ctl.reset(self.tuner.ceiling)
            fish.marker = None
            self._phase('prepare', f'第 {casts} 竿：准备')
            self.log(f'—— 第 {casts} 竿（张力上限 {self.tuner.ceiling:.2f}）——')

            self._start_round()
            how = self._cast_and_hook()
            if how == 'no_bait' and s.get('auto_switch_bait'):
                # 换用鱼饵列表里的第一种，然后重新抛竿
                buttons = self.results.bait_use_buttons(self._frame())
                if buttons:
                    self.work.click_pixel(*buttons[0])
                    self.log('鱼饵用完，已切换到列表里的第一种鱼饵')
                    self.timer.wait(1.5)
                    how = self._cast_and_hook()
            if how == 'no_bait':
                return 'no_bait'
            if how == 'disconnected':
                return 'disconnected'
            if how == 'stopped' or not self.running:
                return 'stopped'
            if how == 'stale_timeout':
                self.timer.wait(1.0)
                continue

            self.log(f'提竿：{how}')
            started = self._wait_fight_start()
            if not self.running:
                return 'stopped'
            if self._stream_dead():
                return 'disconnected'
            if not started:
                outcome = self._peek_result()
                if outcome == 'missed':
                    self.log('提竿时机不对，鱼脱钩了')
                    no_fish_rounds = 0
                    self._finish_cast({'outcome': 'missed'})
                    self.timer.wait(s['fish_wait'])
                    continue
                no_fish_rounds += 1
                self.log(f'没有鱼上钩（连续 {no_fish_rounds} 次）')
                if no_fish_rounds > 1:
                    return 'no_fish'
                self.timer.wait(2.0)
                continue

            no_fish_rounds = 0
            # 支持多阶段大鱼：遛鱼 -> 斩杀 QTE -> 若过场/斩杀后鱼仍存活（沙漏重现）则无缝继续遛鱼，直到真正出结算框！
            total_duration = 0.0
            outcome = None
            for _stage in range(4):
                if _stage == 0 or fish.start_fish or not fish.start_kill:
                    total_duration += self._fight()
                    if not self.running:
                        return 'stopped'
                    if self._stream_dead():
                        self.log('遛鱼途中视频流断开，已安全停止')
                        return 'disconnected'
                self._kill_sequence()
                if not self.running:
                    return 'stopped'
                if self._stream_dead():
                    self.log('斩杀途中视频流断开，已安全停止')
                    return 'disconnected'
                # 过场动画或斩杀结束后若鱼还没上岸（沙漏再次出现），立刻续接遛鱼而非白等 8 秒结算框
                if fish.start_fish:
                    self.log('检测到鱼仍在挣扎，无缝续接遛鱼...')
                    continue
                outcome = self._wait_result()
                if not self.running:
                    return 'stopped'
                if self._stream_dead():
                    self.log('等待结算期间视频流断开，已安全停止')
                    return 'disconnected'
                if outcome is None and fish.start_fish:
                    self.log('等待结算期间重回遛鱼画面，无缝续接遛鱼...')
                    continue
                if outcome is None and fish.start_kill:
                    self.log('等待结算期间出现斩杀界面，立即接管斩杀...')
                    continue
                break

            if outcome in (None, 'ended'):
                try:
                    frame = self._unknown_frame if self._unknown_frame is not None else self._frame()
                    self.log('结算待核对 ' + self.results.diagnose(frame, s.get('save_unknown', False)))
                except Exception as exc:
                    self.log(f'结算诊断失败，继续运行 {exc}')
            if outcome == 'caught':
                fish_count += 1
                no_fish_rounds = 0
            stats = self._finish_cast({'outcome': outcome, 'duration': round(total_duration, 1)})
            self.log({'caught': '上鱼！', 'broke': '鱼线断了', 'ended': '本竿结束',
                      None: '未识别到结算框'}.get(outcome, outcome) +
                     f"（张力峰值 {stats['max_force']:.2f}，点击 {stats['clicks']} 次，用时 {total_duration:.1f}s）")
            # 已识别到结算框时，由下一轮 _start_round 立即点「再钓一次」并在切场后等待，避免对着结算框干发呆
            wait_gap = min(0.4, float(s['fish_wait'])) if outcome is not None else float(s['fish_wait'])
            self.timer.wait(wait_gap)
        return 'stopped'

    def _wait_cast_ready(self, max_wait=2.2, settle_after_seen=0.45, fallback_wait=1.5):
        """等待切回待抛竿界面（检测到「抛竿」按钮后额外稳定 settle_after_seen 秒，避免动画未完就上滑被吞）。"""
        t0 = time.perf_counter()
        while self.running:
            if self.fish.start_fish or self.fish.start_kill:
                return True
            if self.results.cast_ready(self._frame()) is not None:
                self.timer.wait(settle_after_seen)
                return True
            elapsed = time.perf_counter() - t0
            if elapsed >= max_wait:
                break
            self.timer.wait(0.06)
        rem = fallback_wait - (time.perf_counter() - t0)
        if rem > 0 and self.running:
            self.timer.wait(rem)
        return False

    def _start_round(self):
        """已在待抛竿/遛鱼/斩杀中直接衔接；有结算框点「再钓一次」；否则点「开始钓鱼」，均等待抛竿按钮真正就绪。"""
        if self.fish.start_fish or self.fish.start_kill:
            return
        frm = self._frame()
        if self.results.cast_ready(frm) is not None:
            self.timer.wait(0.15)
            return
        outcome, center = self.results.detect(frm)
        if center is not None:
            self.work.click_pixel(*center)
            # 先等结算框消失（若 1.0s 后仍在则补点一次，防止首点打在淡入动画上）
            t0 = time.perf_counter()
            reclicked = False
            while self.running and (time.perf_counter() - t0) < 2.2:
                cur = self._frame()
                if self.results.cast_ready(cur) is not None:
                    self.timer.wait(0.45)
                    return
                _, cur_again = self.results.detect(cur)
                if cur_again is None:
                    break
                if not reclicked and (time.perf_counter() - t0) >= 1.0:
                    reclicked = True
                    self.work.click_pixel(*cur_again)
                self.timer.wait(0.08)
            self._wait_cast_ready(max_wait=2.0, settle_after_seen=0.45, fallback_wait=1.35)
        else:
            self.work.click(self.settings['fish'])
            self._wait_cast_ready(max_wait=2.2, settle_after_seen=0.45, fallback_wait=1.8)

    def _do_cast(self, label='抛竿', extra_dist=0):
        """执行一次真实上滑抛竿：优先以检测到的「抛竿」圆钮中心为起点，留出足够行程与相位驻留。"""
        s = self.settings
        self._phase('cast', label)
        self.log(label)
        frm = self._frame()
        cast_pt = self.results.cast_ready(frm)
        if cast_pt is not None and frm is not None:
            h, w = frm.shape[:2]
            start_rel = [cast_pt[0] / float(w), cast_pt[1] / float(h)]
        else:
            start_rel = s['fish']
        dist = max(self.drag_distance, int(s['region'][1] * 0.24)) + int(extra_dist)
        self.work.drag(start_rel, Direction.UP, dist, step_length=8, step_delay=0.010)
        # 保留 0.22s 抛竿阶段驻留：确保手游完成起手动画，且面板状态条不会一闪而过跳过「抛竿」
        self.timer.wait(0.22)

    def _cast_and_hook(self):
        """上滑抛竿（带抛竿成功校验与自动补抛），然后等咬钩并提竿。返回提竿方式；鱼饵不足时返回 'no_bait'"""
        s, fish = self.settings, self.fish
        if fish.start_fish:
            return 'already'
        # 抛竿前防卡死检查：若大鱼结算框刚淡入遮住了抛竿界面，立刻点「再钓一次」并等抛竿按钮就绪
        _, again_c = self.results.detect(self._frame())
        if again_c is not None:
            self.work.click_pixel(*again_c)
            self._wait_cast_ready(max_wait=2.2, settle_after_seen=0.45, fallback_wait=1.4)
        self._do_cast('上滑抛竿')
        t_cast = time.perf_counter()
        self._phase('wait_bite', '等待咬钩')
        self.hook_latency = self._effective_hook_latency()
        self._last_hook_ctx = None
        tracker = HookTracker(latency=self.hook_latency)
        gauge_checked = False
        height = s['region'][1]
        last_version = -1
        last_check = 0.0
        recast_count = 0
        stale_again_retried = False
        stale_skips = 0
        timeout = max(float(s['delay_s']), 12.0)
        while self.running:
            if fish.start_fish:
                return 'already'
            v, tf, ptr, zones = fish.hook_sample
            decision = ''
            if v != last_version:
                last_version = v
                if zones and not gauge_checked:
                    # 量条刚出现即完成抛竿/结算复核，避免预约时刻再做全屏匹配。
                    frm = self._frame()
                    if self.results.cast_ready(frm) is not None or self.results.detect(frm)[0] is not None:
                        tracker.reset()
                        continue
                    gauge_checked = True
                decision = tracker.feed(tf, ptr, zones, height)
            now = time.perf_counter()
            if not decision:
                decision = tracker.due(now)
            # 有指针但还未起动时继续采样。计时兜底只在持续看不清指针时生效。
            if (not decision and zones and tracker.gauge_first_t is not None
                    and now - tracker.gauge_first_t > 1.4 and tracker.last_speed is None
                    and ptr is None and tracker.missing >= 8):
                decision = 'gauge_timer'
            if decision:
                snap = tracker.snapshot()
                aiming = snap is not None and decision in ('perfect', 'top', 'bottom')
                # 先拒绝过期预约，再判断是否需要复核。等待下一张有效画面重新计算。
                if aiming and now - snap['t_frame'] > 0.16:
                    stale_skips += 1
                    if self._stream_dead():
                        self.log('提竿等待期间视频流断开，已安全停止')
                        return 'disconnected'
                    if now - t_cast > timeout:
                        self.log('提竿超时且当前画面过旧，跳过本次盲点')
                        return 'stale_timeout'
                    self.timer.wait(0.002)
                    continue
                recent = gauge_checked and zones and aiming
                cur_frm = self._frame()
                if not recent and (self.results.cast_ready(cur_frm) is not None
                                   or self.results.detect(cur_frm)[0] is not None):
                    tracker.reset()
                    gauge_checked = False
                else:
                    if not self.running:
                        return 'stopped'
                    if self._stream_dead():
                        self.log('提竿前视频流断开，已安全停止')
                        return 'disconnected'
                    if fish.start_fish:
                        return 'already'
                    self._phase('hook', '提竿')
                    click_t = time.perf_counter()
                    age = click_t - (snap['t_frame'] if aiming else tf)
                    if age > 0.16:
                        stale_skips += 1
                        if self._stream_dead():
                            self.log('提竿前视频流断开，已安全停止')
                            return 'disconnected'
                        if click_t - t_cast > timeout:
                            self.log('提竿超时且当前画面过旧，跳过本次盲点')
                            return 'stale_timeout'
                        self.timer.wait(0.002)
                        continue
                    self.work.click(s['click'])
                    self.log(f'提竿诊断 帧龄 {age*1000:.0f}ms，跳过过期决策 {stale_skips} 次，' +
                             tracker.summary(click_t))
                    if aiming:
                        # 预约只是目标，按实际发出时间重新外推，过期预测不计作命中。
                        y = snap['pointer'] + snap['speed'] * (age + self.hook_latency)
                        decision = 'top' if y < snap['bull0'] else 'bottom' if y > snap['bull1'] else 'perfect'
                        self.hook_stats['predicted'] = decision == 'perfect'
                        self._last_hook_ctx = {
                            'decision': decision,
                            'click_t': click_t,
                            'latency': self.hook_latency,
                            'height': height,
                            **snap,
                        }
                    return {'perfect': '预测命中红心，等待落点', 'top': '预测在红心上方',
                            'bottom': '预测在红心下方', 'gauge_timer': '指针持续不可见，计时补提（未预测）',
                            'gone': '错过窗口，补点', 'late': '接近超时，补点'}[decision]
            if now - last_check > 0.35 and not (gauge_checked and now-tf < 0.2 and zones):
                last_check = now
                frm = self._frame()
                if self.results.bait_empty(frm):
                    self.log('当前使用的鱼饵数量不足')
                    return 'no_bait'
                # 抛竿成功校验：若上滑 0.9s 后「抛竿」按钮仍在画面上，说明刚才上滑被切场动画吞掉，立刻自动补抛！
                if recast_count < 2 and (now - t_cast) >= 0.9:
                    if self.results.cast_ready(frm) is not None:
                        recast_count += 1
                        self.log(f'检测到抛竿未触发，自动补抛（第 {recast_count} 次）')
                        self._do_cast('重新抛竿', extra_dist=20 * recast_count)
                        t_cast = time.perf_counter()
                        tracker.reset()
                        gauge_checked = False
                        self._phase('wait_bite', '等待咬钩')
                        continue
                # 若抛竿后 1.0s 以上画面上仍停在结算框（说明刚才大鱼动画延迟导致空划），立刻补点再钓并重抛，不等 12s 超时！
                if not stale_again_retried and (now - t_cast) >= 1.0:
                    _, stale_again = self.results.detect(frm)
                    if stale_again is not None:
                        stale_again_retried = True
                        self.log('检测到延迟弹出的结算框，立即点击「再钓一次」并重新抛竿')
                        self.work.click_pixel(*stale_again)
                        self._wait_cast_ready(max_wait=2.2, settle_after_seen=0.45, fallback_wait=1.4)
                        self._do_cast('重新抛竿')
                        t_cast = time.perf_counter()
                        tracker.reset()
                        gauge_checked = False
                        self._phase('wait_bite', '等待咬钩')
                        continue
            if now - t_cast > timeout:
                if self._stream_dead():
                    self.log('提竿等待期间视频流断开，已安全停止')
                    return 'disconnected'
                if tf > 0 and time.perf_counter() - tf > 3.0:
                    self.log('提竿超时且画面停更超过 3s，跳过本次盲点')
                    return 'stale_timeout'
                self.work.click(s['click'])
                self.log('提竿超时 ' + tracker.summary(now))
                return '等待有效轨迹超时，按备用延时提竿'
            # 无预约时让出执行时间。临近预约点时只等剩余时间。
            wait = 0.002
            if tracker.fire_at is not None:
                wait = min(wait, max(0.0, tracker.fire_at - time.perf_counter()))
            self.timer.wait(wait)
        return 'stopped'

    def _calibrate_hook(self, samples):
        """根据提竿点击后量条指针真实停稳位置 y_stop，打印实测落点并在开启自动调参时闭环修正提竿提前量。"""
        ctx = self._last_hook_ctx
        self._last_hook_ctx = None
        if not ctx or ctx.get('decision') not in ('perfect', 'top', 'bottom'):
            return
        speed = ctx['speed']
        height = ctx['height']
        scale = max(0.5, height / 448.0)
        if abs(speed) < 60.0 * scale:
            return
        y_stop = estimate_stop_y(samples, ctx['click_t'], speed, height)
        if y_stop is None:
            return
        bull0, bull1, bullseye = ctx['bull0'], ctx['bull1'], ctx['bullseye']
        sign = 1.0 if speed > 0 else -1.0
        err_px = (y_stop - bullseye) * sign   # >0 表示偏晚过头，需增大提前量；<0 表示偏早未到，需减小提前量
        err_ms = (err_px / abs(speed)) * 1000.0
        used_lat = ctx['latency']
        in_red = (bull0 <= y_stop <= bull1)
        self.hook_stats['landing'] = 'red' if in_red else ('late' if err_px > 0 else 'early')
        if in_red:
            self.log(f'实测落点：命中红心（偏差 {err_px:+.1f}px / {err_ms:+.0f}ms，提前量 {used_lat * 1000:.0f}ms）')
        else:
            side = '偏晚过头' if err_px > 0 else '偏早未到'
            self.log(f'实测落点：{side} {err_px:+.1f}px（{err_ms:+.0f}ms，停在 {y_stop:.1f} vs 红心 {bull0:.1f}~{bull1:.1f}）')
        if not self.auto or 'pointer' not in ctx or abs(err_ms) > 100:
            return
        # 以最后一个观测点和实际按下时刻为基准，剔除预约误差；不抵消手动微调。
        frame_age = ctx['click_t'] - ctx['t_frame']
        measured = (y_stop - ctx['pointer']) / speed - frame_age
        if not 0 <= frame_age <= 0.14 or not 0.02 <= measured <= 0.28:
            return
        self._hook_history = (self._hook_history + [measured])[-5:]
        if len(self._hook_history) < 3:
            return
        old = self.hook_base_latency
        delta = median(self._hook_history) - old
        if abs(delta) < 0.006:
            return
        self.hook_base_latency = old + max(-0.008, min(0.008, 0.30 * delta))
        self.hook_latency = self._effective_hook_latency()
        self.log(f'提竿多竿校准 {old*1000:.0f}ms → {self.hook_base_latency*1000:.0f}ms')

    def _wait_fight_start(self, timeout=5.0):
        """提竿后等进入遛鱼；顺便被动采集点击后指针停稳位置用于红心闭环校准（不增加任何额外延时）"""
        start = time.perf_counter()
        samples = []
        last_ver = -1
        calibrated = False
        next_check = start + 0.25
        while self.running:
            now = time.perf_counter()
            if not calibrated and self._last_hook_ctx is not None:
                v, tf, ptr, zones = self.fish.hook_sample
                if v != last_ver:
                    last_ver = v
                    if ptr is not None and tf <= self._last_hook_ctx['click_t'] + 0.65:
                        samples.append((tf, ptr))
                if now - self._last_hook_ctx['click_t'] > 0.65:
                    self._calibrate_hook(samples)
                    calibrated = True
            if self.fish.start_fish:
                if not calibrated and samples:
                    self._calibrate_hook(samples)
                return True
            if now >= next_check and (calibrated or self._last_hook_ctx is None):
                next_check = now + 0.10
                got_result = self.results.detect(self._frame())[0] is not None
            else:
                got_result = False
            if got_result:
                if not calibrated and samples:
                    self._calibrate_hook(samples)
                self.timer.wait(0.25)
                return False
            if now - start > timeout:
                if not calibrated and samples:
                    self._calibrate_hook(samples)
                return False
            self.timer.wait(0.005)
        return False

    def _fight(self):
        """遛鱼：张力控制器决定何时点收线；摆竿、爆发沿用原版规则。返回用时（秒）"""
        s, fish, work = self.settings, self.fish, self.work
        self.ctl.reset(self.tuner.ceiling)
        self._phase('fight', '遛鱼')
        start = last_swing = time.perf_counter()
        ramp_logged = False
        last_burst = -1e9
        last_version = -1
        ended_since = None
        while self.running:
            t = time.perf_counter()
            fishing = fish.start_fish
            if fish.processed_version != last_version:
                last_version = fish.processed_version
                if fishing:
                    self.ctl.on_frame(fish.frame_time, fish.force)
                    if not ramp_logged and 0.60 <= fish.force < 0.99:
                        ramp_logged = True
                        self.log(f'张力首次达到 60% 用时 {t-start:.2f}s，收线 {self.ctl.n_clicks} 次')
            if fishing:
                ended_since = None
                burst_force = (min(float(s['burst_force']), fish.marker - 0.02)
                               if fish.marker else float(s['burst_force']))
                # 当下方爆发条已攒满（>=0.98）而当前自适应上限偏低时，临时抬升冲刺上限至爆发针上方，避免卡在 0.65 放不出大招
                eff_ceiling = None
                if fish.cy_progress >= 0.98:
                    eff_ceiling = min(0.88, max(self.ctl.ceiling, burst_force + 0.035))
                if self.ctl.allow(t, eff_ceiling=eff_ceiling):
                    work.click(s['click'], hold_sec=0.012)
                    self.ctl.on_click(time.perf_counter(), pressed_at=t)
                if fish.is_swing and t - last_swing > 1:
                    fish.is_swing = False
                    last_swing = t
                    swing_pt = s.get('swing_p') or [0.16, 0.78]
                    work.drag(swing_pt, Direction.LEFT, self.drag_distance, step_length=8, step_delay=0.008)
                    work.drag(swing_pt, Direction.RIGHT, self.drag_distance, step_length=8, step_delay=0.008)
                # 爆发防抖冷却 2.4s，避免爆发动画发光期间重复上滑 3 次浪费收线时机
                if fish.cy_progress >= 0.98 and burst_force <= fish.force < 0.99 and t - last_burst > 2.4:
                    last_burst = t
                    burst_dist = max(self.drag_distance, int(s['region'][1] * 0.30))
                    work.drag(s['click'], Direction.UP, burst_dist, step_length=10, step_delay=0.008)
                    self.log('爆发！')
                    self.timer.wait(0.25)
            else:
                if ended_since is None:
                    ended_since = t
                elif t - ended_since > 1.2 or fish.start_kill or self._peek_result() is not None:
                    return t - start
            if t - start > self.MAX_FIGHT or self._stream_dead():
                if not self._stream_dead():
                    self.log('遛鱼超时')
                return t - start
            self.timer.wait(0.003)
        return time.perf_counter() - start

    def _kill_sequence(self):
        """出现斩杀（方向/风火雷电按钮）界面时按提示依次点击"""
        fish = self.fish
        fish.kill_watch = True
        try:
            start = time.perf_counter()
            while self.running and not fish.start_kill and not fish.start_fish:
                if self.results.detect(self._frame())[0] is not None or time.perf_counter() - start > 2.8:
                    return False
                self.timer.wait(0.02)
            if not self.running or not fish.start_kill:
                return False
            self._phase('kill', '斩杀')
            fish.kill_event.set()
            # 略等 0.15s 让全部 QTE 圆形按钮淡入完毕，并要求连续两帧识别出相同的按键序列再开按，避免抢按漏键
            self.timer.wait(0.15)
            wait_res_start = time.perf_counter()
            last_res = None
            last_ver = -1
            stable_hits = 0
            sent_version = None
            while fish.start_kill and self.running:
                if self._stream_dead():
                    return False
                ver = fish.processed_version
                # 冻帧时超时兜底不能重复发送已经执行过的同一帧按键。
                if ver == sent_version:
                    self.timer.wait(0.015)
                    continue
                res = fish.kill_res
                if res:
                    if ver != last_ver:
                        last_ver = ver
                        if res == last_res:
                            stable_hits += 1
                        else:
                            last_res = list(res)
                            stable_hits = 1
                    if stable_hits >= 2 or (time.perf_counter() - wait_res_start) > 0.65:
                        self.log(f"斩杀：{' '.join(res)}")
                        sent_version = ver
                        self.work.kill(res)
                        last_res = None
                        stable_hits = 0
                        wait_res_start = time.perf_counter()
                        # 动态等待而非死睡 2.6s：一旦结算框弹出或退出斩杀界面立刻继续下一阶段
                        t_after = time.perf_counter()
                        while self.running and (time.perf_counter() - t_after) < 1.3:
                            if self._peek_result() is not None or fish.start_fish or not fish.start_kill:
                                break
                            self.timer.wait(0.05)
                        if not fish.start_kill or self._peek_result() is not None:
                            break
                        continue
                else:
                    if time.perf_counter() - wait_res_start > 3.0:
                        break
                self.timer.wait(0.015)
            # 仅当尚未弹出结算框且未回到遛鱼态时短暂缓冲 0.25s
            if self._peek_result() is None and not fish.start_fish:
                self.timer.wait(0.25)
            return True
        finally:
            fish.kill_event.clear()
            fish.kill_watch = False

    def _peek_result(self):
        return self.results.detect(self._frame())[0]

    def _wait_result(self, timeout=9.0):
        self._phase('result', '结算')
        start = time.perf_counter()
        nudge_times = (2.8, 5.2, 7.4)
        nudge_idx = 0
        uncertain_since = None
        last = None
        while self.running:
            if self._stream_dead():
                return None
            frame = self._frame()
            if frame is not None and frame is not last:
                last = frame
                outcome = self.results.detect(frame)[0]
                if outcome in ('caught', 'broke', 'missed'):
                    return outcome
                if outcome == 'ended' and uncertain_since is None:
                    uncertain_since = time.perf_counter()
                    self._unknown_frame = frame
            now = time.perf_counter()
            if uncertain_since is not None:
                # 淡入时按钮可能先于标题出现。复核时禁止发送跳过点击。
                if now - uncertain_since >= 0.45:
                    return 'ended'
                self.timer.wait(0.045)
                continue
            # 若等待结算期间又回到遛鱼态（如爆发动画结束或大鱼二阶段），立刻退出结算等待重入遛鱼
            if self.fish.start_fish:
                return None
            elapsed = now - start
            if self.fish.start_kill:
                if elapsed >= min(timeout, 0.8):
                    return None
                self.timer.wait(0.05)
                continue
            # 大鱼常有破纪录/解锁图鉴/展示过场，超过 2.8s 仍未出「再钓一次」时轻点底部安全空白处加速跳过
            if nudge_idx < len(nudge_times) and elapsed >= nudge_times[nudge_idx]:
                nudge_idx += 1
                self.work.click([0.50, 0.90], hold_sec=0.02)
            if elapsed > timeout:
                return None
            self.timer.wait(0.05)
        return None

    def _finish_cast(self, stats):
        """汇总本竿数据，按结果调整张力上限，并通知界面保存"""
        stats.update(self.hook_stats)
        stats.update(max_force=round(self.ctl.max_force, 3), clicks=self.ctl.n_clicks, model=self.ctl.model())
        # 仅在明确识别为上鱼（caught）或断线（broke）时调整张力上限；严禁把无法辨识底色的 ended 误当断线扣上限
        fought = stats['outcome'] in ('caught', 'broke') and stats.get('duration') is not None
        if self.auto and fought:
            self.tuner.ceiling, why = self.tuner.on_result(stats['outcome'] == 'caught', self.ctl.max_force,
                                                           self.ctl.overshoots)
            self.log(why)
        self.settings['adaptive'] = {
            'ceiling': round(self.tuner.ceiling, 3),
            'hook_lat': round(self.hook_base_latency, 4), 'hook_rev': 2,
            **self.ctl.model(),
        }
        if self.on_cast_end:
            self.on_cast_end(dict(stats, adaptive=dict(self.settings['adaptive'])))
        return stats
