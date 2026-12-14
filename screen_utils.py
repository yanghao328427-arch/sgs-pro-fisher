import ctypes


def get_system_resolution():
    width = ctypes.windll.user32.GetSystemMetrics(0)
    height = ctypes.windll.user32.GetSystemMetrics(1)
    scale = get_system_scale()
    return round(width * scale), round(height * scale)


def get_system_scale():
    """获取系统缩放比例"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        scale = ctypes.windll.shcore.GetScaleFactorForDevice(0) / 100
    except Exception:
        scale = 1
    return scale
