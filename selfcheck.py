# -*- coding: utf-8 -*-
"""打包产物自检（不需要模拟器）：SGSFishing.exe --selfcheck

验证依赖是否齐全、界面资源是否打进包里、adb 是否可用、scrcpy 控制指令编码是否正确。
全部通过返回 0，否则返回 1。
"""
import os
import struct
import subprocess
import sys
import threading

RESULTS = []


def check(name, cond, detail=''):
    status = 'PASS' if cond else 'FAIL'
    RESULTS.append(cond)
    print(f'[{status}] {name}' + (f'  ({detail})' if detail else ''))
    sys.stdout.flush()


class _FakeSocket:
    def __init__(self):
        self.chunks = []

    def send(self, b):
        self.chunks.append(b)


class _FakeParent:
    def __init__(self):
        self.resolution = (800, 448)
        self.control_socket = _FakeSocket()
        self.control_socket_lock = threading.Lock()


def run() -> int:
    print('=' * 60)
    print('三国杀钓鱼助手 打包产物自检')
    print('frozen:', getattr(sys, 'frozen', False), ' python:', sys.version.split()[0])
    print('=' * 60)
    try:
        import numpy
        import cv2
        import av
        import yaml
        import adbutils
        import webview
        import clr  # noqa: F401  桌面窗口依赖 .NET
        import scrcpy
        from scrcpy import const
        from scrcpy import core
        from scrcpy.control import ControlSender
        import app, backends, capture, config, control, coordinate, cv_utils, exit, fish, hook, manual, result, runner  # noqa: F401,A001
        import screen_utils, tension, ui
        check('依赖导入', True, f'numpy {numpy.__version__}, cv2 {cv2.__version__}, av {av.__version__}, '
                                f'adbutils {adbutils.__version__}')
    except Exception as e:  # noqa: BLE001
        check('依赖导入', False, repr(e))
        return 1

    try:
        from cv_utils import cv_imread, get_path
        names = ('u.png', 'd.png', 'l.png', 'r.png', 'feng.png', 'huo.png', 'lei.png', 'dian.png', 'finish.png',
                 'swing.png', 'again.png', 'result_price.png', 'result_broke.png', 'result_missed.png',
                 'bait_empty.png', 'bait_use.png')
        missing = [n for n in names if cv_imread(get_path('assets/' + n)) is None]
        check('模板图片资源', not missing, f'{len(names) - len(missing)}/{len(names)} 张可读取')
    except Exception as e:  # noqa: BLE001
        check('模板图片资源', False, repr(e))

    try:
        web = [n for n in ('index.html', 'app.css', 'app.js') if os.path.isfile(get_path('web/' + n))]
        check('界面资源', len(web) == 3, str(web))
    except Exception as e:  # noqa: BLE001
        check('界面资源', False, repr(e))

    jar = os.path.join(os.path.dirname(os.path.abspath(core.__file__)), 'scrcpy-server.jar')
    check('scrcpy-server.jar 随包分发', os.path.isfile(jar), jar)

    try:
        from adbutils._utils import adb_path
        exe = adb_path()
        out = subprocess.run([exe, 'version'], capture_output=True, text=True, timeout=20)
        check('adb 可执行', out.returncode == 0 and 'Android Debug Bridge' in out.stdout + out.stderr, exe)
    except Exception as e:  # noqa: BLE001
        check('adb 可执行', False, repr(e))

    try:
        parent = _FakeParent()
        ctl = ControlSender(parent)
        ctl.touch(100, 200, const.ACTION_DOWN, 1)
        expected = struct.pack('>B', const.TYPE_INJECT_TOUCH_EVENT) + struct.pack(
            '>BqiiHHHii', const.ACTION_DOWN, 1, 100, 200, 800, 448, 65535, 1, 1)
        check('scrcpy 控制指令编码', parent.control_socket.chunks == [expected])
        client = scrcpy.Client(device=object(), max_fps=30)
        check('scrcpy.Client 可构造', client.resolution is None and client.alive is False)
    except Exception as e:  # noqa: BLE001
        check('scrcpy 控制指令编码', False, repr(e))

    try:
        os.environ.setdefault('FISHING_CONFIG', os.path.join(os.environ.get('TEMP', '.'), 'sgs_selfcheck.yaml'))
        payload = ui.FishingApp().settings_payload()
        check('配置与界面接口可用', len(payload['meta']['fields']) == len(config.FIELDS) and bool(payload['settings']))
    except Exception as e:  # noqa: BLE001
        check('配置与界面接口可用', False, repr(e))

    print('=' * 60)
    if all(RESULTS):
        print('自检全部通过')
        return 0
    print(f'自检失败 {RESULTS.count(False)} 项')
    return 1


if __name__ == '__main__':
    sys.exit(run())
