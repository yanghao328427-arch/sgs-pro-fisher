"""V2.2 定时与开局回归。python -m tools.test_timing"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import config
from runner import FishingRunner
from tension import TensionController
from hook import HookTracker, estimate_stop_y, read_gauge
from tools.selftest import sample

ZONES = [(190,213),(238,261)]
MODEL = dict(g=0.0288, d=0.1837, L=0.2, L_mean=0.16, ceiling=0.88, hook_lat=0.2309)


def simulate(cls, model=MODEL, fps=30, delay=None, fast=True):
    """3ms 调度、12ms 按住，画面反馈总延迟包括模拟器和采集。"""
    ctl = cls(ceiling=model['ceiling'])
    ctl.load_model(model)
    ctl.reset(model['ceiling'])
    ctl.fast_ramp = fast
    delay = delay if delay is not None else model['L']
    force = 0.
    peak = 0.
    history = []
    ready = 0.
    frame = 0
    t60 = None
    release = None
    for k in range(1667):
        t = k * .003
        force *= (1-model['d']*.003)
        if release is not None and t >= release:
            force += model['g']
            if hasattr(ctl,'held'):
                ctl.on_click(t,pressed_at=release-.012)
            else:
                ctl.on_click(t)
            release = None
            ready = t + .003
        history.append(force)
        peak = max(force,peak)
        if t >= frame/fps:
            visible = history[max(0,int((t-delay)/.003))]
            ctl.on_frame(t,visible)
            if visible >= .60 and t60 is None:
                t60 = t
            frame += 1
        if t >= ready and release is None and ctl.allow(t):
            release = t + .012
    return t60,peak


class Timing(unittest.TestCase):
    def runner(self):
        fish = SimpleNamespace(start_fish=False, frame_time=0)
        r = FishingRunner(dict(config.default_settings(), region=(800,448),progress_tracking=.89,adaptive=MODEL.copy()),
                          SimpleNamespace(backend='scrcpy'),fish,log=lambda *args: None)
        return r

    def test_old_latency(self):
        r = self.runner()
        self.assertAlmostEqual(r.hook_latency,.115)
        self.assertAlmostEqual(r.ctl.g,.0288)
        self.assertAlmostEqual(r.tuner.ceiling,.88)
        self.assertEqual(config.sanitize({'adaptive':{'hook_rev':2}})['adaptive']['hook_rev'],2)

    def test_stop_tail(self):
        pts = [(.08,224),(.12,224),(.15,236),(.19,244),(.23,244)]
        self.assertEqual(estimate_stop_y(pts,0,220,448),244)
        self.assertIsNone(estimate_stop_y(pts[:-1],0,220,448))

    def test_feedback(self):
        r=self.runner()
        for i,y in enumerate((252,233,232,234,198,230,252)):
            prev = r.hook_latency
            r._last_hook_ctx = dict(decision='perfect',click_t=1, t_frame=.98,
                                    speed=200, height=448, pointer=225-200*(prev+.02),
                                    latency=prev,bull0=213,bull1=238,bullseye=225)
            r._calibrate_hook([(1.2,y),(1.24,y)])
            self.assertLessEqual(abs(r.hook_latency-prev),.00801)
            if i<3:
                self.assertEqual(r.hook_latency,prev)
        self.assertGreater(r.hook_latency,.115)
        self.assertLess(r.hook_latency,.15)

    def test_transient(self):
        tr=HookTracker(.115)
        for i,p in enumerate([120,127,134,141,222,155]):
            self.assertEqual(tr.feed(i/30,p,ZONES,448),'')
        self.assertAlmostEqual(tr.last_speed,210)
        self.assertEqual(tr.feed(.2,None,[],448),'')
        self.assertEqual(tr.feed(.23,None,[],448),'')

    def test_occlusion(self):
        f=sample('hook_gauge.jpg')
        tr=HookTracker(.115)
        for i,y in enumerate(range(140,239,6)):
            a=f.copy()
            a[133:147,256:267]=f[150:164,256:267]
            a[y-3:y+4,256:267]=f[137:144,256:267]
            p,z=read_gauge(a)
            self.assertAlmostEqual(p,y,delta=1.0)
            tr.feed(i/30,p,z,448)
            self.assertEqual(tr.fixed_zones,ZONES)

    def test_ramp(self):
        for g in (.0177,.022,.0288,.036):
            model=dict(MODEL,g=g)
            slow,_=simulate(TensionController,model,fast=False)
            fast,peak=simulate(TensionController,model)
            self.assertLess(fast,slow)
            self.assertLess(peak,.91)

    def test_delay_jump(self):
        for g in (.0177,.0288,.036,.045):
            for fps in (12,30,60):
                for delay in (.12,.20,.25,.35,.45):
                    with self.subTest(g=g,fps=fps,delay=delay):
                        _,peak=simulate(TensionController,dict(MODEL,g=g),fps,delay)
                        self.assertLess(peak,.91)

    def test_reserve(self):
        c=TensionController(.88)
        c.load_model(MODEL)
        c.reset(.88)
        c.on_frame(1,.25)
        c.on_click(1)
        self.assertTrue(c.allow(1.021))
        self.assertFalse(c.allow(1.55))
        c.on_frame(1.6,.86)
        self.assertFalse(c.allow(1.63))
        self.assertTrue(c.ramp_done)

    def test_wings_only(self):
        f=sample('hook_gauge.jpg')
        for y in [142,165,205,226,235,257,301]:
            a=f.copy()
            a[130:150,249:274]=f[155:175,249:274]
            a[y-3:y+4,249:256]=f[137:144,249:256]
            a[y-3:y+4,267:274]=f[137:144,267:274]
            self.assertAlmostEqual(read_gauge(a)[0],y,delta=1)
        a=f.copy()
        a[130:150,249:274]=f[155:175,249:274]
        self.assertIsNone(read_gauge(a)[0])

    def test_startup_pause(self):
        r=self.runner()
        r._frame=Mock(return_value=None)
        r._do_cast=Mock()
        r.work.click=Mock()
        r.results=Mock()
        r.results.detect.return_value=(None,None)
        r.results.cast_ready.return_value=None
        r.results.bait_empty.return_value=False
        for zones in [ZONES,[(213,213),(238,261)],[(190,213),(238,238)]]:
            for hidden in [True,False]:
                t=[0.]
                def advance(dt):
                    t[0]+=dt
                    i=int(t[0]*30)
                    y=135.5+max(0,i/30-.8)*210
                    r.fish.hook_sample=(i,i/30,None if hidden and i<24 else y,zones)
                advance(0)
                r.timer=SimpleNamespace(wait=advance)
                with patch('runner.time.perf_counter',side_effect=lambda:t[0]):
                    result=r._cast_and_hook()
                self.assertIn('预测命中',result)
                self.assertLess(abs((t[0]-.8+r.hook_latency)*210-90),2.0)
        self.assertEqual(r.work.click.call_count,6)

    def test_no_pointer_fallback(self):
        tr=HookTracker()
        self.assertFalse(tr.feed(0,None,ZONES,448))
        self.assertFalse(tr.feed(.62,None,ZONES,448))
        self.assertEqual(tr.feed(1.13,None,ZONES,448),'gauge_timer')
        self.assertIn('0/3',tr.summary(1.13))

    def test_timed_run(self):
        r=self.runner()
        r._frame=Mock(return_value=None)
        r._do_cast=Mock()
        r.work.click=Mock()
        r.results=Mock()
        r.results.detect.return_value=(None,None)
        r.results.cast_ready.return_value=None
        r.results.bait_empty.return_value=False
        for sign in (1,-1):
            for speed in (165,210,250,320):
                t=[0.]
                def advance(dt):
                    t[0]+=dt
                    i=int(t[0]*30)
                    r.fish.hook_sample=(i,i/30,225.5+sign*(-90+speed*i/30), ZONES)
                advance(0)
                r.timer=SimpleNamespace(wait=advance)
                with patch('runner.time.perf_counter',side_effect=lambda:t[0]):
                    r._cast_and_hook()
                self.assertTrue(r.hook_stats.get('predicted'))
                self.assertLess(abs((t[0]+r.hook_latency)*speed-90),2.0)
        self.assertEqual(r.work.click.call_count,8)


if __name__=='__main__':
    unittest.main()

