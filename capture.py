# -*- coding: utf-8 -*-
"""统一采集入口：根据 capture_mode 自动选择最优后端（MuMu 原生直采 → 窗口直采 → scrcpy）。"""
from backends import MuMuIPCBackend, ScrcpyBackend, WindowCaptureBackend

BACKENDS = {
    'mumu_ipc': MuMuIPCBackend,
    'window': WindowCaptureBackend,
    'scrcpy': ScrcpyBackend,
}

AUTO_ORDER = ('mumu_ipc', 'scrcpy', 'window')


class Capture:
    """采集模拟器画面与触控入口"""

    def __init__(self, settings):
        mode = str(settings.get('capture_mode') or 'auto').strip().lower()
        self.backend = None
        self.backend_name = ''
        self.backend_label = ''
        self.client = None

        if mode in BACKENDS:
            order = (mode,)
        else:
            order = AUTO_ORDER

        errors = []
        for name in order:
            cls = BACKENDS[name]
            try:
                self.backend = cls(settings)
                self.backend_name = cls.name
                self.backend_label = cls.label
                self.client = self.backend.get_client()
                return
            except Exception as e:  # noqa: BLE001
                errors.append(f'{cls.label}: {e}')
                if len(order) > 1:
                    print(f'[{cls.label}] 不可用，尝试下一种方式（{e}）')

        raise ConnectionError('连接模拟器失败：' + '；'.join(errors))

    def quit(self):
        if self.backend is not None:
            try:
                self.backend.quit()
            finally:
                self.backend = None
                self.client = None

    def bind_callback(self, handle):
        self.backend.bind_callback(handle)

    def unbind_callback(self, handle):
        self.backend.unbind_callback(handle)

    def get_client(self):
        return self.client

    def __del__(self):
        try:
            self.quit()
        except Exception:
            pass
