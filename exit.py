import ctypes
import os
import threading
import time

VK_ESCAPE = 27
KEY_PRESSED = 32768


class EscMonitor:
    """后台线程检测 ESC 键，按下后立即结束整个脚本"""

    def __init__(self, settings, on_trigger=None):
        """
        参数：
        - detection_interval: 检测间隔（秒），由 settings['esc_ms'] 指定，默认0.05秒
        - on_trigger: 按下 ESC 时的回调；不传则直接结束整个进程
        """
        self.on_trigger = on_trigger
        self.detection_interval = settings['esc_ms']
        self._exit_flag = False
        self._thread = None
        self.sets = settings
        self._check = self._windows_check

    def _windows_check(self):
        """Windows系统专用检测方法"""
        return ctypes.windll.user32.GetAsyncKeyState(VK_ESCAPE) & KEY_PRESSED != 0

    def _monitor(self):
        """后台监控线程"""
        while not self._exit_flag:
            if self._check():
                print('用户按下 ESC')
                if self.on_trigger is not None:
                    self.on_trigger()
                    return
                os._exit(1)
            time.sleep(self.detection_interval)
            if self._exit_flag:
                break

    def start(self):
        """启动监控"""
        if not self._thread or not self._thread.is_alive():
            self._exit_flag = False
            self._thread = threading.Thread(target=self._monitor, daemon=True)
            self._thread.start()

    def stop(self):
        """停止监控"""
        self._exit_flag = True
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1)
