"""2.1 离线回归。从项目目录执行 python -m tools.test_upgrade。"""
import os
import tempfile
import time
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock

import config
import ui
from runner import FishingRunner
from tools.selftest import sample


class Upgrade(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / 'config.yaml'
        env = patch.dict(os.environ, LOCALAPPDATA=tmp.name, FISHING_CONFIG=str(self.path))
        env.start()
        self.addCleanup(env.stop)
        self.fish = SimpleNamespace(start_kill=False, start_fish=False, frame_time=0,
                                    image_lock=threading.Lock(), image=sample('pond.jpg'))
        self.r = FishingRunner(dict(config.default_settings(), region=(800,448)), object(), self.fish,
                               log=lambda *args: None)
        self.r.work.click = Mock()

    def test_fade(self):
        r = self.r
        r.results.detect = Mock(side_effect=[('ended', None), ('caught', None)])
        r._frame = Mock(side_effect=[object(), object()])
        self.assertEqual(r._wait_result(), 'caught')
        r.work.click.assert_not_called()

    def test_unknown(self):
        self.r.results.detect = Mock(return_value=('ended', None))
        self.assertEqual(self.r._wait_result(), 'ended')
        self.r.results.detect.assert_called_once()
        self.r.work.click.assert_not_called()
        old = self.r.tuner.ceiling
        self.r._finish_cast(dict(outcome='ended', duration=20))
        self.assertEqual(self.r.tuner.ceiling, old)

    def test_late_kill(self):
        self.fish.start_kill = True
        self.r._frame = Mock(side_effect=[self.fish.image, sample('result_catch_rare.png')])
        self.assertEqual(self.r._wait_result(), 'caught')
        self.r.work.click.assert_not_called()

    def test_resume(self):
        self.fish.start_fish = True
        self.assertIsNone(self.r._wait_result())
        self.r.work.click.assert_not_called()

    def test_frozen_kill(self):
        f, r = self.fish, self.r
        f.kill_event = threading.Event()
        f.kill_res, f.processed_version, f.start_kill = ['up'], 17, True
        r.work.kill = Mock()
        r._peek_result = lambda: None
        now = [10.0]
        def tick(delay):
            now[0] += delay
            if now[0] > 14:
                r.stop()
        r.timer = SimpleNamespace(wait=tick)
        with patch('runner.time.perf_counter', side_effect=lambda: now[0]):
            r._kill_sequence()
        r.work.kill.assert_called_once_with(['up'])
        self.assertFalse(f.kill_event.is_set())
        self.assertFalse(f.kill_watch)

    def test_disconnect(self):
        self.fish.frame_time = time.perf_counter() - 30
        self.assertIsNone(self.r._wait_result())
        self.r.work.click.assert_not_called()

    def test_measure(self):
        for y, expected in [(95,'early'), (101,'red'), (108,'late')]:
            self.r._last_hook_ctx = dict(decision='perfect', click_t=0, speed=200, height=448,
                                        bull0=97, bull1=103, bullseye=100, latency=.1)
            self.r._calibrate_hook([(.12,y),(.16,y)])
            self.assertEqual(self.r.hook_stats['landing'],expected)

    def test_totals(self):
        a = ui.FishingApp()
        self.addCleanup(a.close)
        for item in [dict(outcome='caught', predicted=True, landing='late'),
                     dict(outcome='broke', landing='red'), dict(outcome=None),
                     dict(outcome='ended'), dict(outcome='missed', landing='early')]:
            a.count_cast(item)
        self.assertIsNone(a.state()['hourly'])
        a.round_start, a.round_end = 10,130
        s = a.state()
        self.assertEqual([s[k] for k in 'casts caught unknown predicted red early late unmeasured hourly'.split()],
                         [5,1,2,1,1,1,1,2,30])

    def test_preserve_config(self):
        self.path.write_text('port: 5557\nadaptive: {hook_lat: 0.11}\n', encoding='utf8')
        data, err = config.read()
        self.assertIsNone(err)
        self.assertFalse(data['save_unknown'])
        old = self.path.read_bytes()
        with patch('config.yaml.dump', side_effect=OSError):
            with self.assertRaises(OSError):
                config.write(data)
        self.assertEqual(old,self.path.read_bytes())
        config.write(data)
        self.assertEqual(config.read()[0],data)

    def test_diagnostics(self):
        r = self.r.results
        frame = sample('result_broke.jpg')
        self.assertIn('broke=', r.diagnose(frame))
        self.assertFalse(list(self.root.rglob('*.jpg')))
        root = self.root / 'SGSFishingPro' / 'unknown'
        root.mkdir(parents=True)
        for i in range(20):
            (root / f'cast_{i:019}.jpg').touch()
        r.diagnose(frame, True)
        self.assertEqual(len(list(root.glob('*.jpg'))),20)
        self.assertFalse((root/'cast_0000000000000000000.jpg').exists())
        import numpy as np
        self.assertIn('画面尺寸异常', r.diagnose(np.zeros((10, 10, 3), dtype=np.uint8)))
        with patch.dict(os.environ, {'TEMP': str(self.root), 'TMP': str(self.root)}, clear=False):
            os.environ.pop('LOCALAPPDATA', None)
            self.assertIn('画面 ', r.diagnose(frame, True))

    def test_precise_timer(self):
        t0 = time.perf_counter()
        self.r.timer.wait(0.002)
        dt = time.perf_counter() - t0
        self.assertLess(dt, 0.010)
        t1 = time.perf_counter()
        threading.Timer(0.04, self.r.stop).start()
        self.r.timer.wait(2.0)
        self.assertLess(time.perf_counter() - t1, 0.35)

    def test_late_kill_runs_sequence(self):
        r = self.r
        r.max_casts = 1
        r._start_round = Mock()
        r._cast_and_hook = Mock(return_value='预测命中红心，等待落点')
        r._wait_fight_start = Mock(return_value=True)
        r._fight = Mock(return_value=3.0)
        kill_calls = [0]
        def fake_kill():
            kill_calls[0] += 1
            if kill_calls[0] == 2:
                self.fish.start_kill = False
            return True
        r._kill_sequence = fake_kill
        wait_calls = [0]
        def fake_wait():
            wait_calls[0] += 1
            if wait_calls[0] == 1:
                self.fish.start_kill = True
                return None
            return 'caught'
        r._wait_result = fake_wait
        r.timer = SimpleNamespace(wait=lambda _: None)
        self.assertEqual(r.run(), 'max_casts')
        self.assertEqual(kill_calls[0], 2)
        self.assertEqual(r._fight.call_count, 1)

    def test_cast_timeout_and_disconnect(self):
        r = self.r
        r._frame = Mock(return_value=None)
        r._do_cast = Mock()
        r.results = Mock()
        r.results.detect.return_value = (None, None)
        r.results.cast_ready.return_value = None
        r.results.bait_empty.return_value = False
        r.fish = SimpleNamespace(start_fish=False, frame_time=10.0, hook_sample=(1, 10.0, None, ()))
        t = [10.0]
        r.timer = SimpleNamespace(wait=lambda dt: t.__setitem__(0, t[0] + max(dt, 0.5)))
        with patch('runner.time.perf_counter', side_effect=lambda: t[0]):
            self.assertEqual(r._cast_and_hook(), 'disconnected')

    def test_ramp_lag_early_pulldown(self):
        from tension import TensionController
        c = TensionController(0.85)
        c.load_model({'g': 0.03, 'd': 0.18, 'L': 0.20, 'L_mean': 0.16})
        c.reset(0.85)
        c.on_frame(1.0, 0.35)
        c.on_click(1.0)
        # 鱼开局外拉导致张力跌落，不应把 ramp_lag 锁死到 0.55s
        c.on_frame(1.10, 0.22)
        c.on_frame(1.60, 0.30)
        self.assertEqual(c.ramp_lag, 0.0)
        self.assertTrue(c.ramp_response)


if __name__ == '__main__':
    unittest.main()

