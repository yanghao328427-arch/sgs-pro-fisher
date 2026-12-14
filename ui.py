# -*- coding: utf-8 -*-
"""应用核心 + 本地 HTTP 接口。

界面（web/ 目录下的静态页面）通过 http://127.0.0.1:<随机端口>/?t=<令牌> 访问，所有 /api/ 请求都要带
X-Token 请求头，并且只监听本机回环地址。同一个页面既可以用 pywebview 包成桌面窗口，也可以在浏览器里打开。
"""
import collections
import copy
import hmac
import io
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2

import config
import ld14_helper
from capture import Capture
from cv_utils import get_path
from exit import EscMonitor
from fish import Fish
from manual import APP_NAME, APP_VERSION, MANUAL
from runner import FishingRunner, zhuchou
from tension import AdaptiveCeiling

STATIC_FILES = {
    '/': ('index.html', 'text/html; charset=utf-8'),
    '/index.html': ('index.html', 'text/html; charset=utf-8'),
    '/app.css': ('app.css', 'text/css; charset=utf-8'),
    '/app.js': ('app.js', 'application/javascript; charset=utf-8'),
}

MAX_POST_BYTES = 1024 * 1024  # 限制单次本地 POST 请求体不超过 1MB


def _gate_path():
    env = os.environ.get('FISHING_GATE_FILE')
    if env:
        return env
    base = os.environ.get('LOCALAPPDATA') or tempfile.gettempdir()
    return os.path.join(base, 'SGSFishing', 'gate.json')


FINISH_MESSAGES = {
    'no_bait': ('finished', '鱼饵不足：请在游戏弹出的鱼饵列表里选好鱼饵后再开始'),
    'no_fish': ('finished', '钓鱼已完成（连续两竿没有鱼上钩）'),
    'no_fish_converted': ('finished', '钓鱼已完成，竹筹已兑换'),
    'disconnected': ('error', '模拟器视频流已断开或长时间停更，请检查雷电14后重新开始'),
    'stopped': ('idle', '已停止'),
    'preview_stopped': ('idle', '已断开预览'),
    'error': ('error', ''),
}


class _Tee(io.TextIOBase):
    """把 print 输出同时送到界面日志和原来的流（打包成无控制台程序时原来的流可能不存在）"""

    def __init__(self, app, original, src):
        super().__init__()
        self._app, self._original, self._src, self._buf = app, original, src, ''
        self._lock = threading.Lock()

    def writable(self):
        return True

    def write(self, s):
        with self._lock:
            self._buf += s
            while '\n' in self._buf:
                line, self._buf = self._buf.split('\n', 1)
                if line.strip():
                    self._app.log(line.rstrip(), self._src)
            if self._original is not None:
                try:
                    self._original.write(s)
                except Exception:  # noqa: BLE001
                    pass
        return len(s)

    def flush(self):
        if self._original is not None:
            try:
                self._original.flush()
            except Exception:  # noqa: BLE001
                pass


class Session(threading.Thread):
    """一次连接：kind='preview' 只采集画面；kind='fishing' 跑完整钓鱼流程"""

    def __init__(self, app, settings, kind):
        super().__init__(daemon=True)
        self.app, self.settings, self.kind = app, settings, kind
        self.stop_event = threading.Event()
        self.ready = threading.Event()
        self.runner = None
        self.fish = None
        self.cap = None
        self.esc_mon = None
        self.reason = None
        self.error = None

    def request_stop(self):
        self.stop_event.set()
        if self.runner is not None:
            self.runner.stop()

    def _on_esc(self):
        self.app.log('检测到 ESC，正在停止…', 'warn')
        self.request_stop()

    def _on_cast_end(self, stats):
        self.app.count_cast(stats)

    def run(self):
        app, settings = self.app, self.settings
        try:
            if self.kind == 'fishing' and settings.get('global_esc_stop', False):
                self.esc_mon = EscMonitor(settings, on_trigger=self._on_esc)
                self.esc_mon.start()
            app.set_status('connecting', '正在连接模拟器…' if self.kind == 'fishing' else '正在连接模拟器（仅预览）…')
            fish = Fish(settings)
            self.fish = fish
            if self.stop_event.is_set():
                self.reason = 'preview_stopped' if self.kind == 'preview' else 'stopped'
                return
            cap = Capture(settings)
            self.cap = cap
            cap.bind_callback(fish.update_frame)
            start = time.perf_counter()
            while 'region' not in settings and time.perf_counter() - start < 10 and not self.stop_event.is_set():
                time.sleep(0.25)
            if self.stop_event.is_set():
                self.reason = 'preview_stopped' if self.kind == 'preview' else 'stopped'
                return
            if 'region' not in settings:
                raise RuntimeError('已连接但暂未收到画面，请确认模拟器已进入安卓桌面或钓鱼界面')
            with app.lock:
                app.fish, app.cap = fish, cap
            self.ready.set()
            if self.kind == 'preview':
                app.set_status('preview', '实时预览中（只采集画面，不会点击游戏）')
                self.stop_event.wait()
                self.reason = 'preview_stopped'
            else:
                with app.lock:
                    app.round_start = time.monotonic()
                app.set_status('running', '')
                self.runner = FishingRunner(settings, cap.get_client(), fish, log=app.log, on_cast_end=self._on_cast_end)
                if self.stop_event.is_set():
                    self.runner.stop()
                self.reason = self.runner.run()
                if self.reason == 'no_fish' and settings['conversion']:
                    zhuchou(settings, self.runner.work)
                    self.reason = 'no_fish_converted'
        except Exception as e:  # noqa: BLE001
            self.error = str(e) or repr(e)
            app.log(f'出错：{self.error}', 'err')
            self.reason = 'error'
        finally:
            self.ready.set()
            self._teardown()

    def _teardown(self):
        try:
            if self.esc_mon is not None:
                self.esc_mon.stop()
                self.esc_mon = None
        except Exception:
            pass
        try:
            if self.fish is not None:
                self.fish.stop()
        except Exception as e:  # noqa: BLE001
            self.app.log(f'停止识别线程时出错：{e}', 'err')
        try:
            if self.cap is not None:
                self.cap.quit()
        except Exception as e:  # noqa: BLE001
            self.app.log(f'断开模拟器时出错：{e}', 'err')
        with self.app.lock:
            self.app.fish = self.app.cap = None
            if self.kind == 'fishing' and self.app.round_start is not None:
                self.app.round_end = time.monotonic()
                c = self.app.counters
                self.app.log(f"本轮汇总 {c['casts']} 竿，上鱼 {c['caught']}，未知 {c['unknown']}，"
                             f"预测红心 {c['predicted']}，实测红心 {c['red']}，偏早 {c['early']}，"
                             f"偏晚 {c['late']}，未测 {c['unmeasured']}")
        reason = self.reason
        if reason == 'error' and self.stop_event.is_set():
            reason = 'stopped'                 # 用户主动停止时，连接失败不算出错
        status, message = FINISH_MESSAGES.get(reason, ('finished', ''))
        if reason == 'error':
            message = self.error
        self.app.set_status(status, message)
        self.app.log(f'—— 本轮结束（{self.reason}）——', 'sys')


def empty_counts():
    return dict.fromkeys(('casts', 'caught', 'broke', 'missed', 'unknown', 'predicted',
                          'red', 'early', 'late', 'unmeasured'), 0)


class FishingApp:
    def __init__(self, log_file=None):
        self.lock = threading.RLock()
        self.token = secrets.token_urlsafe(16)
        self.status = 'idle'
        self.message = ''
        self.settings = config.default_settings()
        self.counters = empty_counts()
        self.round_start = self.round_end = None
        self.session = None
        self.fish = None
        self.cap = None
        self.server = None
        self.port = None
        self.closed = threading.Event()
        self.on_quit_window = None
        self._log_seq = 0
        self._logs = collections.deque(maxlen=2000)
        self._preview_cache = (0.0, None)
        self._fps = (time.perf_counter(), 0, 0.0)
        self._log_file = open(log_file, 'a', encoding='utf-8') if log_file else None
        data, _ = config.read()
        if data and data.get('load_save'):
            self.settings = data

    # ---------- 日志 ----------
    def log(self, text, src='app'):
        text = str(text)
        with self.lock:
            self._log_seq += 1
            self._logs.append((self._log_seq, time.strftime('%H:%M:%S'), text, src))
            if self._log_file is not None:
                try:
                    self._log_file.write(f'{time.strftime("%Y-%m-%d %H:%M:%S")} [{src}] {text}\n')
                    self._log_file.flush()
                except Exception:  # noqa: BLE001
                    pass

    def install_log_tee(self):
        sys.stdout = _Tee(self, sys.__stdout__, 'sys')
        sys.stderr = _Tee(self, sys.__stderr__, 'err')

    def logs_since(self, since):
        with self.lock:
            return [l for l in self._logs if l[0] > since]

    def set_status(self, status, message=''):
        with self.lock:
            self.status = status
            self.message = message

    def count_cast(self, stats):
        with self.lock:
            self.counters['casts'] += 1
            outcome = stats.get('outcome')
            if outcome == 'caught':
                self.counters['caught'] += 1
            elif outcome == 'broke':
                self.counters['broke'] += 1
            elif outcome == 'missed':
                self.counters['missed'] += 1
            else:
                self.counters['unknown'] += 1
            self.counters['predicted'] += int(bool(stats.get('predicted')))
            landing = stats.get('landing')
            self.counters[landing if landing in ('red', 'early', 'late') else 'unmeasured'] += 1
        adaptive = stats.get('adaptive')
        if adaptive:
            self.settings['adaptive'] = dict(adaptive)
            if os.path.exists(config.config_path()) or self.settings.get('load_save'):
                try:
                    config.write(self.settings)
                except Exception as e:  # noqa: BLE001
                    self.log(f'保存配置时出错：{e}', 'err')

    # ---------- 会话 ----------
    def _ensure_idle(self):
        s = self.session
        if s is not None and s.is_alive():
            raise RuntimeError('上一轮还在结束中，请稍等几秒再试')

    def start(self, settings, kind):
        self._ensure_idle()
        settings = config.sanitize(settings)
        if 'adaptive' not in settings and isinstance(self.settings.get('adaptive'), dict):
            settings['adaptive'] = dict(self.settings['adaptive'])
        with self.lock:
            self.settings = settings
            if kind == 'fishing':
                self.counters = empty_counts()
                self.round_start = self.round_end = None
        self.session = Session(self, settings, kind)
        self.log('开始钓鱼' if kind == 'fishing' else '测试连接（仅预览）')
        self.session.start()
        return True

    def test_connection(self, settings, timeout=25.0):
        self.start(settings, 'preview')
        ok = self.session.ready.wait(timeout)
        if not ok:
            self.stop('preview')
            return {'ok': False, 'error': '连接超时'}
        if self.session.stop_event.is_set():
            return {'ok': False, 'error': '已取消连接', 'cancelled': True}
        if self.session.error:
            return {'ok': False, 'error': self.session.error}
        region = self.settings.get('region') or (None, None)
        self.log(f'连接成功，画面 {region[0]}x{region[1]}')
        return {'ok': True, 'resolution': region}

    # ---------- 免口令直通与雷电14快捷接口 ----------
    def is_unlocked(self):
        return True

    def gate_payload(self):
        return {'unlocked': True, 'saved_code': '', 'ad_url': ''}

    def unlock(self, code=None):
        return {'ok': True, 'unlocked': True}

    def launch_ld14(self):
        ok, msg = ld14_helper.launch_ldplayer(0)
        self.log(msg, 'app' if ok else 'warn')
        return {'ok': ok, 'message': msg, 'ld': ld14_helper.get_ldplayer_status()}

    def stop(self, kind=None):
        s = self.session
        if s is not None and s.is_alive():
            if kind is None or s.kind == kind:
                s.request_stop()
                if self.status in ('connecting', 'running', 'preview'):
                    self.set_status('stopping', '正在停止…')
        return True

    def shutdown(self):
        self.stop()
        self.closed.set()
        if self.on_quit_window is not None:
            try:
                self.on_quit_window()
            except Exception:
                pass

    # ---------- 状态 ----------
    def state(self):
        with self.lock:
            st = {
                'status': self.status, 'message': self.message, 'version': APP_VERSION,
                'port': self.settings.get('port'), 'connected': self.fish is not None and self.settings.get('region') is not None,
                'backend': self.cap.backend_label if self.cap is not None else '',
                'perf_mode': bool(self.settings.get('perf_mode', False)),
                'region': list(self.settings.get('region') or (0, 0)), 'preview': self.fish is not None,
                'tension': None, 'burst': None, 'pred': None, 'clicks': 0, 'fps': 0.0,
                'fishing': False, 'kill': False, 'pointer': None, 'marker': None,
                'ceiling': 0.0, 'burst_force': float(self.settings.get('burst_force', 0.8)),
                'calibrated': False, 'model': {}, 'phase': ['idle', '未开始'], 'casts': 0,
            }
            st.update(self.counters)
            elapsed = 0 if self.round_start is None else (self.round_end or time.monotonic()) - self.round_start
            st['hourly'] = round(st['caught'] * 3600 / elapsed, 1) if elapsed >= 60 else None
            fish, session = self.fish, self.session
        if session is not None and session.runner is not None:
            runner = session.runner
            ctl = runner.ctl
            st['phase'] = list(runner.phase)
            st['ceiling'] = round(float(runner.tuner.ceiling), 3)
            st['clicks'] = ctl.n_clicks
            st['model'] = ctl.model()
            st['calibrated'] = ctl.n_gain > 0 and ctl.n_lat > 0
            if ctl.frames:
                st['pred'] = round(max(0.0, float(ctl.predict(time.perf_counter()))), 3)
        else:
            adaptive = self.settings.get('adaptive') if isinstance(self.settings.get('adaptive'), dict) else None
            saved = adaptive.get('ceiling') if adaptive and self.settings.get('auto_tune', True) else None
            st['ceiling'] = round(float(AdaptiveCeiling(self.settings.get('progress_tracking', 0.85), saved).ceiling), 3)
            st['model'] = {k: adaptive.get(k) for k in ('g', 'd', 'L')} if adaptive else {}
            st['calibrated'] = bool(adaptive and 'L' in adaptive)
        if fish is not None and self.settings.get('region'):
            st['fishing'] = bool(fish.start_fish)
            # 只有遛鱼中（左上角有沙漏）时才有张力条，其它画面不显示读数
            st['tension'] = round(float(fish.force), 3) if st['fishing'] else None
            st['burst'] = round(float(fish.cy_progress), 3) if st['fishing'] else None
            st['kill'] = bool(fish.start_kill)
            st['pointer'] = None if fish.hook_pointer is None else round(float(fish.hook_pointer), 1)
            st['marker'] = None if fish.marker is None else round(float(fish.marker), 3)
            t, v, fps = self._fps
            version = fish.frame_version
            if v > version:                       # 换了新的会话：重新统计
                t, v, fps = time.perf_counter(), version, 0.0
            if t > 0 and version > v:
                now = time.perf_counter()
                inst = (version - v) / max(1e-6, now - t)
                fps = inst if fps == 0.0 else 0.65 * fps + 0.35 * inst
                self._fps = (now, version, fps)
            st['fps'] = round(fps, 1)
        return st

    def preview_jpeg(self):
        """最新一帧画面，叠加张力条 / 爆发进度 / 斩杀区 / 爆发点 / 提竿量条的识别框"""
        if self.status == 'running' and self.settings.get('perf_mode'):
            return None
        now = time.perf_counter()
        cached = self._preview_cache[1]
        if cached is not None and now - self._preview_cache[0] < 0.12:
            return cached
        fish = self.fish
        if fish is None or fish.image is None or not self.settings.get('region'):
            return None
        with fish.image_lock:
            vis = fish.image.copy()
        w, h = self.settings['region']
        try:
            if fish.force_tl is not None:
                for tl, br, color in ((fish.force_tl, fish.force_br, (45, 212, 191)),
                                      (fish.cy_tl, fish.cy_br, (245, 158, 11)),
                                      (fish.kill_tl, fish.kill_br, (248, 113, 113))):
                    cv2.rectangle(vis, tuple(tl), tuple(br), color, 1)
                if fish.marker is not None:
                    mx = int(fish.force_tl[0] + fish.marker * (fish.force_br[0] - fish.force_tl[0]))
                    cv2.line(vis, (mx, fish.force_tl[1] - 4), (mx, fish.force_br[1] + 4), (56, 189, 248), 2)
                for key, color in (('click', (45, 212, 191)), ('fish', (168, 85, 247))):
                    p = (round(w * self.settings[key][0]), round(h * self.settings[key][1]))
                    cv2.drawMarker(vis, p, color, cv2.MARKER_CROSS, 14, 2)
                if fish.hook_zones:
                    gx0, gx1 = fish.hook_x if fish.hook_x else (int(w * 0.31), int(w * 0.35))
                    gx0, gx1 = max(0, gx0 - 10), min(w - 1, gx1 + 10)
                    for (a, b), color in zip(fish.hook_zones, ((45, 212, 191), (45, 212, 191))):
                        cv2.line(vis, (gx0, int(a)), (gx1, int(a)), color, 2)
                        cv2.line(vis, (gx0, int(b)), (gx1, int(b)), color, 2)
                    if fish.hook_pointer is not None:
                        py = int(fish.hook_pointer)
                        cv2.line(vis, (max(0, gx0 - 6), py), (min(w - 1, gx1 + 6), py), (248, 113, 113), 2)
                if fish.swing_coord is not None:
                    cv2.rectangle(vis, tuple(fish.swing_coord[0]), tuple(fish.swing_coord[1]), (251, 191, 36), 1)
            if fish.start_fish:
                info = f'tension {fish.force:.2f}   burst {fish.cy_progress:.2f}'
            elif fish.hook_pointer is not None:
                info = 'hook gauge'
            else:
                info = 'idle'
            cv2.putText(vis, f'{info}   {int(self._fps[2])} fps', (12, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                        (255, 255, 255), 2)
            ok, buf = cv2.imencode('.jpg', vis, [cv2.IMWRITE_JPEG_QUALITY, 72])
            data = buf.tobytes() if ok else None
        except Exception:  # noqa: BLE001
            data = None
        self._preview_cache = (now, data)
        return data

    # ---------- 设置 ----------
    def settings_payload(self):
        return {'settings': copy.deepcopy(self.settings), 'meta': config.field_meta(),
                'path': config.config_path(), 'exists': os.path.exists(config.config_path())}

    def update_settings(self, settings):
        merged = dict(self.settings)
        merged.update(config.sanitize(settings))
        self.settings = config.sanitize(merged)
        return self.settings_payload()

    def load_settings_file(self):
        data, err = config.read()
        if err:
            return {'ok': False, 'error': err}
        if data is None:
            return {'ok': False, 'error': '配置文件不存在'}
        self.settings = data
        self.log('已读取配置文件')
        return {'ok': True, 'settings': copy.deepcopy(data)}

    def save_settings_file(self, settings):
        self.settings = config.sanitize(dict(self.settings, **(settings or {})))
        try:
            path = config.write(self.settings)
        except Exception as e:  # noqa: BLE001
            return {'ok': False, 'error': str(e)}
        self.log(f'配置已保存：{path}')
        return {'ok': True, 'path': path}

    def reset_settings(self):
        self.settings = config.default_settings()
        return copy.deepcopy(self.settings)

    def open_config_dir(self):
        path = os.path.normpath(config.config_path())
        if os.path.exists(path):
            subprocess.Popen(['explorer', f'/select,{path}'])
        else:
            subprocess.Popen(['explorer', os.path.dirname(path)])
        return {'ok': True}

    def export_diag(self):
        """导出诊断包（当前原始帧 + 最近提竿量条帧 + 环境与日志），方便排查不同模拟器/画质问题"""
        base = os.environ.get('LOCALAPPDATA') or tempfile.gettempdir()
        folder = os.path.join(base, 'SGSFishing', 'diag_' + time.strftime('%Y%m%d_%H%M%S'))
        os.makedirs(folder, exist_ok=True)
        saved_frames = 0
        fish = self.fish
        if fish is not None:
            with fish.image_lock:
                cur = fish.image.copy() if fish.image is not None else None
            if cur is not None:
                cv2.imencode('.png', cur)[1].tofile(os.path.join(folder, 'current_frame.png'))
                saved_frames += 1
            for i, (_, frm) in enumerate(list(fish._recent_hook_frames), 1):
                cv2.imencode('.png', frm)[1].tofile(os.path.join(folder, f'hook_frame_{i}.png'))
                saved_frames += 1
        info = {
            'version': APP_VERSION,
            'time': time.strftime('%Y-%m-%d %H:%M:%S'),
            'status': self.status,
            'backend': self.cap.backend_label if self.cap is not None else '',
            'region': list(self.settings.get('region') or (0, 0)),
            'fps': round(float(self._fps[2]), 1),
            'settings': copy.deepcopy(self.settings),
            'recent_logs': [f'[{t}] {m}' for _, t, m, _ in list(self._logs)[-80:]],
        }
        with open(os.path.join(folder, 'diag_info.json'), 'w', encoding='utf-8') as f:
            json.dump(info, f, ensure_ascii=False, indent=2)
        if os.name == 'nt':
            try:
                subprocess.Popen(['explorer', os.path.normpath(folder)])
            except Exception:
                pass
        self.log(f'已导出诊断包（含 {saved_frames} 张原始帧）：{folder}')
        return {'ok': True, 'path': folder, 'frames': saved_frames}

    # ---------- HTTP ----------
    def serve(self):
        app = self

        class Handler(BaseHTTPRequestHandler):
            server_version = 'SGSFishing'
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def _send(self, code, body, ctype='application/json; charset=utf-8', extra=None):
                if isinstance(body, (dict, list)):
                    body = json.dumps(body, ensure_ascii=False).encode('utf-8')
                elif isinstance(body, str):
                    body = body.encode('utf-8')
                self.send_response(code)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-store')
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _authorized(self, query=''):
                host = self.headers.get('Host', '').strip().lower()
                if host not in (f'127.0.0.1:{app.port}', f'localhost:{app.port}'):
                    self._send(403, {'ok': False, 'error': 'forbidden host'})
                    return False
                # <img> 这类请求带不了自定义请求头，所以也接受查询参数里的令牌
                token = self.headers.get('X-Token') or dict(p.split('=', 1) for p in query.split('&') if '=' in p).get('t', '')
                if not hmac.compare_digest(str(token), str(app.token)):
                    self._send(403, {'ok': False, 'error': 'bad token'})
                    return False
                return True

            def do_GET(self):
                path, _, query = self.path.partition('?')
                if path in STATIC_FILES or path.startswith('/api/'):
                    if path.startswith('/api/') and not self._authorized(query):
                        return
                    try:
                        self._route_get(path, query)
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                        pass
                    except Exception as e:  # noqa: BLE001
                        app.log(f'接口出错 {path}：{e}', 'err')
                        self._send(500, {'ok': False, 'error': str(e)})
                else:
                    self._send(404, {'ok': False, 'error': 'not found'})

            def _route_get(self, path, query):
                if path in STATIC_FILES:
                    name, ctype = STATIC_FILES[path]
                    with open(get_path('web/' + name), 'rb') as f:
                        self._send(200, f.read(), ctype)
                elif path == '/api/state':
                    self._send(200, app.state())
                elif path == '/api/logs':
                    params = dict(p.split('=', 1) for p in query.split('&') if '=' in p)
                    since = int(params.get('since', 0))
                    lines = app.logs_since(since)
                    self._send(200, {'lines': lines, 'next': lines[-1][0] if lines else since})
                elif path == '/api/preview.jpg':
                    data = app.preview_jpeg()
                    if data is None:
                        self._send(404, {'ok': False, 'error': 'no frame'})
                    else:
                        self._send(200, data, 'image/jpeg')
                elif path == '/api/settings':
                    self._send(200, app.settings_payload())
                elif path == '/api/manual':
                    self._send(200, MANUAL)
                elif path == '/api/gate':
                    self._send(200, app.gate_payload())
                elif path == '/api/ld_status':
                    self._send(200, ld14_helper.get_ldplayer_status())
                else:
                    self._send(404, {'ok': False, 'error': 'not found'})

            def do_POST(self):
                if not self._authorized():
                    return
                try:
                    length = int(self.headers.get('Content-Length') or 0)
                except ValueError:
                    self._send(400, {'ok': False, 'error': 'invalid content-length'})
                    return
                if length < 0 or length > MAX_POST_BYTES:
                    self._send(413, {'ok': False, 'error': 'payload too large'})
                    return
                raw = self.rfile.read(length) if length else b''
                try:
                    body = json.loads(raw.decode('utf-8')) if raw else {}
                except ValueError:
                    body = {}
                path = self.path.partition('?')[0]
                try:
                    self._route_post(path, body)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                except Exception as e:  # noqa: BLE001
                    app.log(f'接口出错 {path}：{e}', 'err')
                    self._send(500, {'ok': False, 'error': str(e)})

            def _route_post(self, path, body):
                if path == '/api/start':
                    if app.status in ('connecting', 'running', 'stopping'):
                        self._send(409, {'ok': False, 'error': '正在运行中，请先停止'})
                        return
                    if app.status == 'preview' and app.session is not None:
                        app.stop('preview')
                        app.session.join(1.8)
                    app.start(body.get('settings') or {}, 'fishing')
                    self._send(200, {'ok': True})
                elif path == '/api/stop':
                    app.stop()
                    self._send(200, {'ok': True})
                elif path == '/api/test':
                    if app.status in ('connecting', 'running', 'stopping'):
                        self._send(409, {'ok': False, 'error': '正在运行中，请先停止'})
                        return
                    if app.status == 'preview' and app.session is not None:
                        app.stop('preview')
                        app.session.join(1.8)
                    self._send(200, app.test_connection(body.get('settings') or {}, timeout=12.0))
                elif path == '/api/gate/unlock':
                    self._send(200, app.unlock(body.get('code')))
                elif path == '/api/launch_ld':
                    self._send(200, app.launch_ld14())
                elif path == '/api/settings':
                    self._send(200, app.update_settings(body.get('settings') or {}))
                elif path == '/api/settings/save':
                    self._send(200, app.save_settings_file(body.get('settings')))
                elif path == '/api/settings/load':
                    self._send(200, app.load_settings_file())
                elif path == '/api/settings/defaults':
                    self._send(200, {'ok': True, 'settings': app.reset_settings()})
                elif path == '/api/open_config':
                    self._send(200, app.open_config_dir())
                elif path == '/api/diag':
                    self._send(200, app.export_diag())
                elif path == '/api/quit':
                    self._send(200, {'ok': True})
                    threading.Thread(target=app.shutdown, daemon=True).start()
                else:
                    self._send(404, {'ok': False, 'error': 'not found'})

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self.port

    @property
    def url(self):
        return f'http://127.0.0.1:{self.port}/?t={self.token}'

    def wait(self):
        """阻塞到界面请求退出"""
        self.closed.wait()

    def close(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        if self._log_file is not None:
            self._log_file.close()
