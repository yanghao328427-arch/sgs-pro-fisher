# -*- coding: utf-8 -*-
"""多模拟器采集与触控后端。

支持三种后端（auto 模式自动按优先级选择）：
1. mumu_ipc ：MuMu 12 / MuMu Nx 原生共享内存接口（external_renderer_ipc.dll）
              单帧 ~1ms、无 H.264 压缩色偏、极低 CPU、支持最小化、原生触控零 ADB 延迟。
2. window   ：Windows PrintWindow(PW_RENDERFULLCONTENT) 窗口直采 + ADB/scrcpy 触控
              兼容雷电 / 蓝叠 / 夜神 / 逍遥 / MuMu 等所有主流模拟器，无视频编解码开销、无压缩色偏。
3. scrcpy   ：ADB + scrcpy 视频流（限宽 800、降码率至 2.5Mbps 减负），作为真机/云手机/最小化兜底。
"""
import ctypes
import ctypes.wintypes as wt
import json
import math
import os
import subprocess
import threading
import time

import cv2
import numpy as np
import scrcpy
import ld14_helper

ld14_helper.ensure_adb_env()
from adbutils import AdbError, adb

# ---------- 通用触控接口（兼容 MuMuController） ----------

class _MuMuIPCControl:
    """兼容 scrcpy.control.ControlSender 的 touch / swipe 接口，直接走 MuMu 原生 IPC"""

    def __init__(self, dll, connect_id, display_id=0):
        self._dll = dll
        self._cid = connect_id
        self._did = display_id
        self._lock = threading.Lock()
        self._has_finger = hasattr(dll, 'nemu_input_event_finger_touch_down')

    def touch(self, x, y, action=scrcpy.ACTION_DOWN, touch_id=1):
        ix, iy = int(round(x)), int(round(y))
        with self._lock:
            if action in (scrcpy.ACTION_DOWN, scrcpy.ACTION_MOVE):
                if self._has_finger:
                    self._dll.nemu_input_event_finger_touch_down(self._cid, self._did, int(touch_id), ix, iy)
                else:
                    self._dll.nemu_input_event_touch_down(self._cid, self._did, ix, iy)
            elif action == scrcpy.ACTION_UP:
                if self._has_finger:
                    self._dll.nemu_input_event_finger_touch_up(self._cid, self._did, int(touch_id))
                else:
                    self._dll.nemu_input_event_touch_up(self._cid, self._did)

    def swipe(self, start_x, start_y, end_x, end_y, move_step_length=5, move_steps_delay=0.005):
        sx, sy, ex, ey = int(round(start_x)), int(round(start_y)), int(round(end_x)), int(round(end_y))
        dist = math.hypot(ex - sx, ey - sy)
        steps = max(4, min(20, int(dist / max(4, move_step_length))))
        self.touch(sx, sy, scrcpy.ACTION_DOWN, 1)
        for i in range(1, steps + 1):
            t = i / steps
            self.touch(sx + (ex - sx) * t, sy + (ey - sy) * t, scrcpy.ACTION_MOVE, 1)
            time.sleep(move_steps_delay)
        self.touch(ex, ey, scrcpy.ACTION_UP, 1)


class _ScaledTouchControl:
    """将识别空间（如缩放后的 800x450）的像素触控坐标精确线性映射到物理触控通道分辨率（如 1600x900 或 scrcpy 160x90）。"""

    def __init__(self, inner, src_res_fn, dst_res_fn):
        self._inner = inner
        self._src_res_fn = src_res_fn
        self._dst_res_fn = dst_res_fn

    def _map_xy(self, x, y):
        sw, sh = self._src_res_fn()
        dw, dh = self._dst_res_fn()
        if sw <= 0 or sh <= 0 or dw <= 0 or dh <= 0 or (sw == dw and sh == dh):
            return int(round(x)), int(round(y))
        return int(round(x * dw / float(sw))), int(round(y * dh / float(sh)))

    def touch(self, x, y, action=scrcpy.ACTION_DOWN, touch_id=1):
        mx, my = self._map_xy(x, y)
        return self._inner.touch(mx, my, action, touch_id)

    def swipe(self, start_x, start_y, end_x, end_y, move_step_length=5, *args):
        sx, sy = self._map_xy(start_x, start_y)
        ex, ey = self._map_xy(end_x, end_y)
        sw, _ = self._src_res_fn()
        dw, _ = self._dst_res_fn()
        scaled_step = max(1, int(round(move_step_length * (dw / float(max(1, sw))))))
        return self._inner.swipe(sx, sy, ex, ey, scaled_step, *args)


class _AdbInputControl:
    """纯 ADB input 兜底控制器（仅在 scrcpy 不可用时使用）"""

    def __init__(self, device, resolution):
        self._device = device
        self._res = resolution
        self._down_xy = None
        self._lock = threading.Lock()

    def touch(self, x, y, action=scrcpy.ACTION_DOWN, touch_id=1):
        with self._lock:
            if action == scrcpy.ACTION_DOWN:
                self._down_xy = (int(round(x)), int(round(y)))
            elif action == scrcpy.ACTION_UP:
                px, py = self._down_xy or (int(round(x)), int(round(y)))
                self._down_xy = None
                self._device.shell(f'input tap {px} {py}')

    def swipe(self, start_x, start_y, end_x, end_y, move_step_length=5, move_steps_delay=0.005):
        with self._lock:
            self._device.shell(
                f'input swipe {int(round(start_x))} {int(round(start_y))} '
                f'{int(round(end_x))} {int(round(end_y))} 120'
            )


class _BackendClient:
    """统一客户端句柄：向 MuMuController / FishingRunner 暴露 .control / .backend / .default_hook_latency"""

    def __init__(self, control, backend, default_hook_latency):
        self.control = control
        self.backend = backend
        self.default_hook_latency = default_hook_latency
        self.resolution = None


# ---------- 1. MuMu 12 / Nx 原生 IPC 后端 ----------

def _find_mumu_roots():
    """查找本机 MuMu 12 / Nx 安装根目录"""
    roots = []
    seen = set()

    def _add(p):
        if not p:
            return
        norm = os.path.normpath(p)
        low = norm.lower()
        if low not in seen and os.path.isdir(norm):
            seen.add(low)
            roots.append(norm)

    # 1) 从正在运行的 MuMu 进程反查安装目录
    if os.name == 'nt':
        try:
            out = subprocess.check_output(
                ['powershell', '-NoProfile', '-Command',
                 "Get-Process MuMuNxMain,MuMuNxDevice,MuMuPlayer -ErrorAction SilentlyContinue "
                 "| Select-Object -ExpandProperty Path"],
                timeout=3, stderr=subprocess.DEVNULL, creationflags=0x08000000
            ).decode('utf-8', errors='ignore')
            for line in out.splitlines():
                p = line.strip()
                if not p or not os.path.isfile(p):
                    continue
                cur = os.path.dirname(p)
                for _ in range(5):
                    if (os.path.isfile(os.path.join(cur, 'nx_main', 'sdk', 'external_renderer_ipc.dll'))
                            or os.path.isfile(os.path.join(cur, 'shell', 'sdk', 'external_renderer_ipc.dll'))
                            or os.path.isfile(os.path.join(cur, 'shell', 'external_renderer_ipc.dll'))):
                        _add(cur)
                        break
                    nxt = os.path.dirname(cur)
                    if nxt == cur:
                        break
                    cur = nxt
        except Exception:
            pass

    # 2) 常见安装路径
    for drive in ('C:', 'D:', 'E:', 'F:'):
        for sub in (
            r'Program Files\Netease\MuMuPlayer-12.0',
            r'Program Files\Netease\MuMuPlayerGlobal-12.0',
            r'Program Files\Netease\MuMu Player 12',
            r'Program Files\Netease\MuMuPlayer',
            r'tools\MuMuPlayer',
            r'MuMuPlayer',
            r'MuMuPlayer-12.0',
        ):
            _add(os.path.join(drive + os.sep, sub))
    return roots


def _locate_mumu_dll_and_manager(root):
    """在 MuMu 根目录下定位 external_renderer_ipc.dll 与 MuMuManager.exe"""
    dll_cands = [
        os.path.join(root, 'nx_main', 'sdk', 'external_renderer_ipc.dll'),
        os.path.join(root, 'shell', 'sdk', 'external_renderer_ipc.dll'),
        os.path.join(root, 'shell', 'external_renderer_ipc.dll'),
        os.path.join(root, 'nx_device', '12.0', 'shell', 'sdk', 'external_renderer_ipc.dll'),
    ]
    mgr_cands = [
        os.path.join(root, 'nx_main', 'MuMuManager.exe'),
        os.path.join(root, 'shell', 'MuMuManager.exe'),
    ]
    dll = next((p for p in dll_cands if os.path.isfile(p)), None)
    mgr = next((p for p in mgr_cands if os.path.isfile(p)), None)
    return dll, mgr


def _query_mumu_instances(mgr_path):
    """调用 MuMuManager.exe info -v all 获取实例列表"""
    if not mgr_path or not os.path.isfile(mgr_path):
        return []
    try:
        out = subprocess.check_output(
            [mgr_path, 'info', '-v', 'all'],
            timeout=4, stderr=subprocess.DEVNULL, creationflags=0x08000000
        ).decode('utf-8', errors='ignore').strip()
        if not out:
            return []
        data = json.loads(out)
        if isinstance(data, dict):
            if 'index' in data:
                return [data]
            return [v for v in data.values() if isinstance(v, dict)]
    except Exception:
        pass
    return []


def _choose_mumu_index(instances, port):
    """根据用户配置的端口匹配运行中的 MuMu 实例索引"""
    running = [it for it in instances if it.get('is_android_started')]
    if not running:
        return None
    # 1) 精确匹配 adb_port
    for it in running:
        try:
            if int(it.get('adb_port', -1)) == int(port):
                return int(it['index'])
        except (TypeError, ValueError):
            pass
    # 2) 如果只运行了一个 MuMu 实例且端口是常见默认端口（7555 / 16384），直接绑定该实例
    if len(running) == 1 and int(port) in (7555, 16384):
        try:
            return int(running[0]['index'])
        except (TypeError, ValueError):
            pass
    # 3) 按 MuMu 12 标准端口规律 (16384 + 32 * idx) 推算
    if int(port) >= 16384 and (int(port) - 16384) % 32 == 0:
        idx = (int(port) - 16384) // 32
        for it in running:
            try:
                if int(it['index']) == idx:
                    return idx
            except (TypeError, ValueError):
                pass
    return None


class MuMuIPCBackend:
    """MuMu 12 / MuMu Nx 原生共享内存直采 + 原生 IPC 触控"""

    name = 'mumu_ipc'
    label = 'MuMu 原生直采'
    default_hook_latency = 0.040

    def __init__(self, settings):
        if os.name != 'nt':
            raise RuntimeError('MuMu IPC 仅支持 Windows')
        self.port = int(settings['port'])
        self.cap_fps = max(10, min(120, int(settings.get('cap_fps', 30))))
        self._dll = None
        self._cid = 0
        self._did = 0
        self._running = False
        self._thread = None
        self._callbacks = []
        self._cb_lock = threading.Lock()
        self.resolution = None
        self.client = None
        self._connect()

    def _connect(self):
        roots = _find_mumu_roots()
        if not roots:
            raise RuntimeError('未检测到运行中的 MuMu 12 / Nx 模拟器')
        last_err = '未找到匹配的运行中 MuMu 实例'
        for root in roots:
            dll_path, mgr_path = _locate_mumu_dll_and_manager(root)
            if not dll_path:
                continue
            instances = _query_mumu_instances(mgr_path)
            idx = _choose_mumu_index(instances, self.port)
            if idx is None:
                continue
            dll = ctypes.CDLL(dll_path)
            dll.nemu_connect.argtypes = [ctypes.c_wchar_p, ctypes.c_int]
            dll.nemu_connect.restype = ctypes.c_int
            dll.nemu_disconnect.argtypes = [ctypes.c_int]
            dll.nemu_capture_display.argtypes = [
                ctypes.c_int, ctypes.c_uint, ctypes.c_int,
                ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int), ctypes.c_void_p,
            ]
            dll.nemu_capture_display.restype = ctypes.c_int
            if hasattr(dll, 'nemu_input_event_finger_touch_down'):
                dll.nemu_input_event_finger_touch_down.argtypes = [
                    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int
                ]
                dll.nemu_input_event_finger_touch_up.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
            if hasattr(dll, 'nemu_input_event_touch_down'):
                dll.nemu_input_event_touch_down.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
                dll.nemu_input_event_touch_up.argtypes = [ctypes.c_int, ctypes.c_int]

            cid = dll.nemu_connect(root, idx)
            if cid <= 0:
                # 部分旧版 MuMu 12 传 shell 目录
                alt = os.path.dirname(os.path.dirname(dll_path))
                cid = dll.nemu_connect(alt, idx)
            if cid <= 0:
                last_err = f'nemu_connect 失败 (idx={idx})'
                continue

            w, h = ctypes.c_int(0), ctypes.c_int(0)
            ret = dll.nemu_capture_display(cid, 0, 0, ctypes.byref(w), ctypes.byref(h), None)
            if ret != 0 or w.value <= 0 or h.value <= 0:
                dll.nemu_disconnect(cid)
                last_err = f'nemu_capture_display 探测失败 (ret={ret})'
                continue

            self._dll = dll
            self._cid = cid
            phys_res = (int(w.value), int(h.value))
            self._phys_resolution = phys_res
            if phys_res[0] > 960:
                vis_res = (800, max(1, int(round(phys_res[1] * 800.0 / phys_res[0]))))
            else:
                vis_res = phys_res
            self.resolution = vis_res
            raw_ctrl = _MuMuIPCControl(dll, cid, self._did)
            ctrl = _ScaledTouchControl(raw_ctrl, lambda: self.resolution, lambda: self._phys_resolution)
            self.client = _BackendClient(ctrl, self.name, self.default_hook_latency)
            self.client.resolution = self.resolution
            print(f'已通过 MuMu 原生共享内存直采连接（实例 #{idx}，物理 {w.value}x{h.value} -> 识别 {vis_res[0]}x{vis_res[1]}，目标 {self.cap_fps} fps）')
            self._start_loop()
            return
        raise RuntimeError(last_err)

    def _start_loop(self):
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self):
        interval = 1.0 / self.cap_fps
        w = ctypes.c_int(self.resolution[0])
        h = ctypes.c_int(self.resolution[1])
        buf_size = w.value * h.value * 4
        buf = (ctypes.c_ubyte * buf_size)()
        next_t = time.perf_counter()
        while self._running:
            ret = self._dll.nemu_capture_display(self._cid, self._did, buf_size, ctypes.byref(w), ctypes.byref(h), buf)
            if ret == 0 and w.value > 0 and h.value > 0:
                need = w.value * h.value * 4
                if need != buf_size:
                    buf_size = need
                    buf = (ctypes.c_ubyte * buf_size)()
                    continue
                arr = np.frombuffer(buf, dtype=np.uint8).reshape((h.value, w.value, 4))
                bgr = cv2.cvtColor(np.flipud(arr), cv2.COLOR_RGBA2BGR)
                if bgr.shape[1] > 960:
                    nh = max(1, int(round(bgr.shape[0] * 800.0 / bgr.shape[1])))
                    bgr = cv2.resize(bgr, (800, nh), interpolation=cv2.INTER_AREA)
                self.resolution = (bgr.shape[1], bgr.shape[0])
                with self._cb_lock:
                    cbs = list(self._callbacks)
                for cb in cbs:
                    try:
                        cb(bgr)
                    except Exception:
                        pass
            next_t += interval
            sleep_s = next_t - time.perf_counter()
            if sleep_s > 0.001:
                time.sleep(sleep_s)
            else:
                next_t = time.perf_counter()

    def bind_callback(self, handle):
        with self._cb_lock:
            if handle not in self._callbacks:
                self._callbacks.append(handle)

    def unbind_callback(self, handle):
        with self._cb_lock:
            if handle in self._callbacks:
                self._callbacks.remove(handle)

    def get_client(self):
        return self.client

    def quit(self):
        self._running = False
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        if self._dll is not None and self._cid > 0:
            try:
                self._dll.nemu_disconnect(self._cid)
            except Exception:
                pass
            self._cid = 0


# ---------- 2. 通用窗口直采后端（兼容雷电 / 蓝叠 / 夜神 / 逍遥 / MuMu） ----------

_EMU_PROCESS_NAMES = (
    'dnplayer.exe', 'ldplayer.exe',
    'mumuplayer.exe', 'mumunxdevice.exe', 'mumunxmain.exe', 'mumuvmmsvc.exe',
    'hd-player.exe', 'bluestacks.exe',
    'nox.exe', 'noxvmhandle.exe',
    'memu.exe',
    'androidemulator.exe', 'androidemulatoren.exe', 'androidemulatorex.exe',
)
_EMU_TOP_CLASSES = (
    'ldplayermainframe',
    'nox',
    'subwin',
)
_BLOCKED_TOP_CLASSES = (
    'chrome_widgetwin_1', 'chrome_widgetwin_0', 'mozillawindowclass',
    'cabinetwclass', 'progman', 'workerw', 'consolewindowclass', 'cascadia_hosting_window_class',
)
_RENDER_CLASS_EXACT = (
    'renderwindow', 'nemudisplay', 'nemuwin', 'bluestacksapp', 'screenboardclassname',
)


def _get_hwnd_process_name(hwnd):
    """查询窗口所属进程的 exe 文件名（小写），查询失败返回空字符串。"""
    if os.name != 'nt':
        return ''
    try:
        u32 = ctypes.WinDLL('user32', use_last_error=True)
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        pid = wt.DWORD(0)
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ''
        # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        hproc = k32.OpenProcess(0x1000, False, pid.value)
        if not hproc:
            return ''
        try:
            buf = ctypes.create_unicode_buffer(520)
            sz = wt.DWORD(520)
            if k32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(sz)):
                return os.path.basename(buf.value).lower()
        finally:
            k32.CloseHandle(hproc)
    except Exception:
        pass
    return ''


def _is_real_emulator_window(top_cls_low, proc_name_low, has_emu_render_child):
    """严格判定顶层窗口是否为真实安卓模拟器（拒绝 Chrome/Electron/Antigravity/VSCode/资源管理器等普通窗口）。"""
    if any(b in top_cls_low for b in _BLOCKED_TOP_CLASSES):
        return False
    if any(c == top_cls_low for c in _EMU_TOP_CLASSES):
        return True
    if proc_name_low and proc_name_low in _EMU_PROCESS_NAMES:
        return True
    if has_emu_render_child:
        return True
    return False


def _find_emulator_render_hwnd():
    """在当前桌面严格查找真实模拟器的安卓画面渲染子窗口句柄（TheRender / nemudisplay 等）"""
    if os.name != 'nt':
        return None, None
    u32 = ctypes.WinDLL('user32', use_last_error=True)
    WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    u32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
    u32.EnumWindows.restype = wt.BOOL
    u32.EnumChildWindows.argtypes = [wt.HWND, WNDENUMPROC, wt.LPARAM]
    u32.EnumChildWindows.restype = wt.BOOL
    u32.IsWindowVisible.argtypes = [wt.HWND]
    u32.IsIconic.argtypes = [wt.HWND]
    u32.GetWindowTextLengthW.argtypes = [wt.HWND]
    u32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    u32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    u32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]

    matches = []

    def enum_top(hwnd, _):
        if not u32.IsWindowVisible(hwnd) or u32.IsIconic(hwnd):
            return True
        r = wt.RECT()
        u32.GetClientRect(hwnd, ctypes.byref(r))
        if r.right < 320 or r.bottom < 180:
            return True

        tcb = ctypes.create_unicode_buffer(128)
        u32.GetClassNameW(hwnd, tcb, 128)
        top_cls_low = tcb.value.lower()
        if any(b in top_cls_low for b in _BLOCKED_TOP_CLASSES):
            return True

        n = u32.GetWindowTextLengthW(hwnd)
        title = ''
        if n > 0:
            tb = ctypes.create_unicode_buffer(n + 1)
            u32.GetWindowTextW(hwnd, tb, n + 1)
            title = tb.value

        # 扫描子窗口，寻找真正的安卓 OpenGL/DX 渲染控件（如雷电 TheRender / RenderWindow）
        best_child = None
        has_exact_render_child = False

        def enum_child(ch, _p):
            nonlocal best_child, has_exact_render_child
            if not u32.IsWindowVisible(ch):
                return True
            cr = wt.RECT()
            u32.GetClientRect(ch, ctypes.byref(cr))
            if cr.right < 320 or cr.bottom < 180:
                return True
            ccb = ctypes.create_unicode_buffer(128)
            u32.GetClassNameW(ch, ccb, 128)
            c_cls = ccb.value.lower()

            cn = u32.GetWindowTextLengthW(ch)
            c_txt = ''
            if cn > 0:
                ctb = ctypes.create_unicode_buffer(cn + 1)
                u32.GetWindowTextW(ch, ctb, cn + 1)
                c_txt = ctb.value.lower()

            is_exact = (c_cls in _RENDER_CLASS_EXACT) or (c_txt == 'therender')
            if is_exact:
                has_exact_render_child = True

            # 雷电内部 TheRender 下还有一层 subWin，优先绑 RenderWindow (TheRender) 避免 PrintWindow 黑屏
            priority = 4.0 if (c_cls == 'renderwindow' or c_txt == 'therender') else (3.0 if is_exact else 1.0)
            ratio = cr.right / max(1, cr.bottom)
            if 1.5 <= ratio <= 2.0:
                priority *= 1.3
            score = (cr.right * cr.bottom) * priority
            if best_child is None or score > best_child[0]:
                best_child = (score, ch, cr.right, cr.bottom)
            return True

        u32.EnumChildWindows(hwnd, WNDENUMPROC(enum_child), 0)
        proc_low = _get_hwnd_process_name(hwnd)
        if not _is_real_emulator_window(top_cls_low, proc_low, has_exact_render_child):
            return True

        target_hwnd = best_child[1] if best_child is not None else hwnd
        tw = best_child[2] if best_child is not None else r.right
        th = best_child[3] if best_child is not None else r.bottom
        # 雷电 LDPlayerMainFrame / dnplayer.exe 给予最高匹配权重
        emu_rank = 10 if (top_cls_low == 'ldplayermainframe' or proc_low == 'dnplayer.exe') else 5
        matches.append((emu_rank, tw * th, target_hwnd, title or proc_low or 'AndroidEmulator'))
        return True

    u32.EnumWindows(WNDENUMPROC(enum_top), 0)
    if not matches:
        return None, None

    matches.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return matches[0][2], matches[0][3]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ('biSize', wt.DWORD), ('biWidth', wt.LONG), ('biHeight', wt.LONG),
        ('biPlanes', wt.WORD), ('biBitCount', wt.WORD), ('biCompression', wt.DWORD),
        ('biSizeImage', wt.DWORD), ('biXPelsPerMeter', wt.LONG), ('biYPelsPerMeter', wt.LONG),
        ('biClrUsed', wt.DWORD), ('biClrImportant', wt.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [('bmiHeader', _BITMAPINFOHEADER), ('bmiColors', wt.DWORD * 3)]


def _grab_hwnd_bgr(hwnd):
    """通过 PrintWindow(PW_RENDERFULLCONTENT=2) 抓取窗口客户区 BGR 图像"""
    u32 = ctypes.WinDLL('user32', use_last_error=True)
    gdi32 = ctypes.WinDLL('gdi32', use_last_error=True)
    u32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    u32.GetWindowDC.argtypes = [wt.HWND]
    u32.GetWindowDC.restype = wt.HDC
    u32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    u32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
    u32.PrintWindow.restype = wt.BOOL
    gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
    gdi32.CreateCompatibleDC.restype = wt.HDC
    gdi32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = wt.HBITMAP
    gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
    gdi32.SelectObject.restype = wt.HGDIOBJ
    gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wt.HDC]
    gdi32.GetDIBits.argtypes = [
        wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.POINTER(_BITMAPINFO), wt.UINT
    ]

    r = wt.RECT()
    if not u32.GetClientRect(hwnd, ctypes.byref(r)):
        return None
    w, h = int(r.right), int(r.bottom)
    if w <= 0 or h <= 0:
        return None
    hdc = u32.GetWindowDC(hwnd)
    if not hdc:
        return None
    memdc = gdi32.CreateCompatibleDC(hdc)
    hbmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    old = gdi32.SelectObject(memdc, hbmp)
    try:
        # PW_CLIENTONLY (1) | PW_RENDERFULLCONTENT (2) = 3
        ok = u32.PrintWindow(hwnd, memdc, 3)
        if not ok:
            ok = u32.PrintWindow(hwnd, memdc, 2)
        if not ok:
            return None
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB
        buf = np.empty((h, w, 4), dtype=np.uint8)
        lines = gdi32.GetDIBits(memdc, hbmp, 0, h, buf.ctypes.data, ctypes.byref(bmi), 0)
        if lines <= 0:
            return None
        bgr = buf[:, :, :3].copy()
        if w > 960:
            nh = max(1, int(round(h * 800.0 / w)))
            bgr = cv2.resize(bgr, (800, nh), interpolation=cv2.INTER_AREA)
        return bgr
    finally:
        gdi32.SelectObject(memdc, old)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(memdc)
        u32.ReleaseDC(hwnd, hdc)


def _connect_adb_device(target, timeout=15):
    host, _, port_s = str(target).rpartition(':')
    ip = host or '127.0.0.1'
    port = int(port_s) if port_s.isdigit() else 5555
    return ld14_helper.resolve_adb_device(ip, port, timeout=timeout)


class WindowCaptureBackend:
    """通用窗口直采（PrintWindow）+ ADB/scrcpy 触控，兼容雷电/蓝叠/夜神/逍遥/MuMu"""

    name = 'window'
    label = '窗口直采'
    default_hook_latency = 0.055

    def __init__(self, settings):
        if os.name != 'nt':
            raise RuntimeError('窗口直采仅支持 Windows')
        self.target = settings['ip'] + ':' + str(settings['port'])
        self.cap_fps = max(10, min(120, int(settings.get('cap_fps', 30))))
        self._hwnd, self._title = _find_emulator_render_hwnd()
        if not self._hwnd:
            raise RuntimeError('未找到可见的模拟器窗口（请勿最小化模拟器）')
        probe = _grab_hwnd_bgr(self._hwnd)
        if probe is None or float(probe.mean()) < 1.0:
            raise RuntimeError(f'窗口直采探测黑屏（{self._title}），将自动切换其他采集方式')
        self.resolution = (probe.shape[1], probe.shape[0])
        self._device = _connect_adb_device(self.target)
        phys_res = ld14_helper.query_physical_resolution(self._device) or self.resolution
        # 触控优先复用 scrcpy 低延迟触控（极低码率 1fps 仅保活控制通道），并将 800x450 识别坐标重映射至实际触控分辨率
        self._scrcpy_ctl = None
        try:
            sc = scrcpy.Client(device=self._device, max_width=800, bitrate=200_000, max_fps=1)
            sc.start(True, True)
            self._scrcpy_ctl = sc
            ctrl = _ScaledTouchControl(sc.control, lambda: self.resolution, lambda: sc.resolution or self.resolution)
        except Exception:
            raw_adb_ctl = _AdbInputControl(self._device, phys_res)
            ctrl = _ScaledTouchControl(raw_adb_ctl, lambda: self.resolution, lambda: phys_res)
        self.client = _BackendClient(ctrl, self.name, self.default_hook_latency)
        self.client.resolution = self.resolution
        self._callbacks = []
        self._cb_lock = threading.Lock()
        self._running = True
        print(f'已通过窗口直采连接（{self._title}，物理 {phys_res[0]}x{phys_res[1]} -> 识别 {self.resolution[0]}x{self.resolution[1]}，目标 {self.cap_fps} fps）')
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self):
        interval = 1.0 / self.cap_fps
        next_t = time.perf_counter()
        while self._running:
            frame = _grab_hwnd_bgr(self._hwnd)
            if frame is not None:
                with self._cb_lock:
                    cbs = list(self._callbacks)
                for cb in cbs:
                    try:
                        cb(frame)
                    except Exception:
                        pass
            next_t += interval
            sleep_s = next_t - time.perf_counter()
            if sleep_s > 0.001:
                time.sleep(sleep_s)
            else:
                next_t = time.perf_counter()

    def bind_callback(self, handle):
        with self._cb_lock:
            if handle not in self._callbacks:
                self._callbacks.append(handle)

    def unbind_callback(self, handle):
        with self._cb_lock:
            if handle in self._callbacks:
                self._callbacks.remove(handle)

    def get_client(self):
        return self.client

    def quit(self):
        self._running = False
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        if self._scrcpy_ctl is not None:
            try:
                self._scrcpy_ctl.stop()
            except Exception:
                pass
            self._scrcpy_ctl = None


# ---------- 3. scrcpy 优化兜底后端 ----------

class ScrcpyBackend:
    """ADB + scrcpy 视频流（限宽 800、码率 2.5Mbps 减负）"""

    name = 'scrcpy'
    label = 'scrcpy 视频流'
    default_hook_latency = 0.095

    def __init__(self, settings):
        self.target = settings['ip'] + ':' + str(settings['port'])
        self.client = None
        self.device = None
        print('等待模拟器连接（scrcpy）')
        try:
            self.device = _connect_adb_device(self.target, timeout=20)
            self.client = scrcpy.Client(
                device=self.device,
                max_width=800,
                bitrate=2_500_000,
                max_fps=int(settings.get('cap_fps', 30)),
            )
            self.client.backend = self.name
            self.client.default_hook_latency = self.default_hook_latency
            self.client.start(True, True)
            print(f'已通过 scrcpy 连接（{self.target}，限宽 800，目标 {settings.get("cap_fps", 30)} fps）')
        except Exception:
            self.quit()
            raise

    def bind_callback(self, handle):
        self.client.add_listener(scrcpy.EVENT_FRAME, handle)

    def unbind_callback(self, handle):
        self.client.remove_listener(scrcpy.EVENT_FRAME, handle)

    def get_client(self):
        return self.client

    def quit(self):
        if self.client is not None:
            try:
                self.client.stop()
            except Exception:
                pass
            self.client = None
