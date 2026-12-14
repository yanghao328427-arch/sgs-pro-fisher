"""用真实收帧回调、识别线程和控制循环回放，不连接设备，不发送游戏点击。"""
import threading
import time
import unittest
from statistics import median
from types import SimpleNamespace
from unittest.mock import Mock, patch

from runner import FishingRunner
from tools.selftest import make_fish, sample


class ThreadedCapture(unittest.TestCase):
    def setUp(self):
        self.fish, settings = make_fish()
        self.addCleanup(self.fish.stop)
        self.r = FishingRunner(settings, SimpleNamespace(backend='scrcpy'), self.fish, log=print)
        self.r.work = Mock()
        self.r._do_cast = Mock()
        self.gauge = sample('hook_gauge.jpg')
        self.pond = sample('pond.jpg')
        time.sleep(.06)

    def send(self, frames, fps):
        start = time.perf_counter()
        def produce():
            for i,frame in enumerate(frames):
                time.sleep(max(0, start + i/fps - time.perf_counter()))
                self.fish.update_frame(frame)
        th = threading.Thread(target=produce)
        th.start()
        self.addCleanup(th.join)
        return start

    def test_realtime(self):
        f = self.fish
        start = self.send([self.gauge]*60,30)
        seen = {}
        while time.perf_counter() - start < 2.05:
            ver,tf,p,z = f.hook_sample
            if tf >= start and z and p is not None and ver not in seen:
                seen[ver] = (time.perf_counter()-tf)*1000
            self.r.timer.wait(.002)
        print(f'60 帧输入，识别 {len(seen)} 帧，帧龄中位数 {median(seen.values()):.1f}ms')
        self.assertGreaterEqual(len(seen), 50)
        self.assertLess(median(seen.values()), 40)

    def test_moving_pointer(self):
        frames = [self.pond]*8
        for i in range(27):
            y = 109 + 8*i
            a = self.gauge.copy()
            a[130:150,249:274] = self.gauge[155:175,249:274]
            a[y-3:y+5,249:274] = self.gauge[137:145,249:274]
            frames.append(a)
        start = self.send(frames,30)
        stop = threading.Timer(1.45,self.r.stop)
        stop.start()
        try:
            outcome = self.r._cast_and_hook()
        finally:
            stop.cancel()
        self.assertIn('预测命中', outcome)
        self.r.work.click.assert_called_once()
        t = self.r._last_hook_ctx['click_t'] - start - 8/30
        projected = 109 + 240*(t+self.r.hook_latency)
        print(f'模拟点击 {t*1000:.1f}ms，按设定延迟推算落点 {projected:.1f}px')
        self.assertTrue(213 <= projected <= 238)

    def test_stale_deadline(self):
        # 复现旧日志中 2535ms 后指针停更、约 269ms 后仍发送预约的情况。
        r = self.r
        r._frame = Mock(return_value=None)
        r.results = Mock()
        r.results.detect.return_value = (None,None)
        r.results.cast_ready.return_value = None
        r.results.bait_empty.return_value = False
        fake = SimpleNamespace(start_fish=False,frame_time=0)
        r.fish = fake
        t = [2.456]
        def step(dt):
            t[0] += dt
            ver,tf,ptr = (1,2.456,183.) if t[0]<2.535 else (2,2.535,191.5)
            fake.hook_sample = (ver,tf,ptr,[(190,213),(238,261)])
            if t[0]>3.1:
                r.stop()
        step(0)
        r.timer = SimpleNamespace(wait=step)
        with patch('runner.time.perf_counter',side_effect=lambda:t[0]):
            self.assertEqual(r._cast_and_hook(),'stopped')
        r.work.click.assert_not_called()


if __name__ == '__main__':
    unittest.main()

