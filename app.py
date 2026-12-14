# -*- coding: utf-8 -*-
"""程序主入口（支持 pywebview 桌面窗口 + Edge --app 独立窗口兜底 + 命令行自检）。

    python app.py              桌面窗口（pywebview WebView2 优先，Edge 独立应用窗次之）
    python app.py --browser    在默认浏览器打开同一个界面
    python app.py --serve      只启动本地服务并打印地址
    python app.py --selfcheck  不开窗口，检查依赖和资源是否齐全
    python app.py --selftest   运行完整 10 张实机录帧与控制器回归自检
    python app.py --uitest     打开窗口做一次界面 DOM/API 自检后退出
"""
import ctypes
import os
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser

APP_NAME = '三国杀钓鱼 Pro (雷电14增强版)'


def _enable_dpi_awareness():
    for fn in (
        lambda: ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)),
        lambda: ctypes.windll.shcore.SetProcessDpiAwareness(2),
        lambda: ctypes.windll.user32.SetProcessDPIAware(),
    ):
        try:
            fn()
            return
        except Exception:
            continue


def _ensure_std_streams():
    if sys.stdout is None:
        sys.stdout = open(os.devnull, 'w', encoding='utf-8')
    if sys.stderr is None:
        sys.stderr = open(os.devnull, 'w', encoding='utf-8')


def _find_edge_exe():
    for p in (
        r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
    ):
        if os.path.isfile(p):
            return p
    return None


def _open_fallback_window(url):
    """当 pywebview 不可用时，优先用 Edge --app 模式弹出无地址栏独立桌面窗口，最后回退普通浏览器。"""
    edge = _find_edge_exe()
    if edge and '--browser' not in sys.argv:
        try:
            subprocess.Popen([edge, f'--app={url}', '--window-size=1140,800'])
            return
        except Exception:
            pass
    webbrowser.open(url)


def _log_path():
    base = os.environ.get('LOCALAPPDATA') or tempfile.gettempdir()
    folder = os.path.join(base, 'SGSFishingPro')
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, 'app.log')
    try:
        if os.path.exists(path) and os.path.getsize(path) > 2_000_000:
            os.replace(path, path + '.1')
    except OSError:
        pass
    return path


def _fatal(title, text):
    try:
        ctypes.windll.user32.MessageBoxW(0, text, title, 0x10)
    except Exception:
        pass


def run(argv):
    import ld14_helper
    from manual import APP_DATE, APP_VERSION
    from ui import FishingApp

    ld14_helper.ensure_adb_env()
    app = FishingApp(log_file=_log_path())
    app.install_log_tee()

    def on_error(exc_type, exc, tb):
        import traceback
        app.log('未捕获的异常：' + ''.join(traceback.format_exception(exc_type, exc, tb)), 'err')

    sys.excepthook = on_error
    threading.excepthook = lambda args: on_error(args.exc_type, args.exc_value, args.exc_traceback)

    app.serve()
    ld_st = ld14_helper.get_ldplayer_status()
    app.log(
        f'{APP_NAME} V{APP_VERSION} ({APP_DATE}) 启动，本地端口 {app.port} | '
        f"雷电目录: {ld_st['ld_dir'] or '未检测到'} | 在线设备: {ld_st['online_serials'] or '无'}"
    )
    if '--serve' in argv:
        print(f'URL={app.url}', flush=True)
        app.wait()
        app.close()
        return 0

    try:
        import webview
    except Exception as e:
        app.log(f'pywebview 组件不可用（{e}），切换至独立应用窗口打开', 'warn')
        webview = None

    if webview is None or '--browser' in argv:
        _open_fallback_window(app.url)
        app.wait()
        app.close()
        return 0

    window = webview.create_window(
        f'{APP_NAME} V{APP_VERSION}',
        app.url,
        width=1140,
        height=800,
        min_size=(940, 640),
        background_color='#0b0f17',
        text_select=True,
    )

    def _destroy_win_safe():
        try:
            window.destroy()
        except Exception:
            pass

    app.on_quit_window = _destroy_win_safe

    def on_closing():
        # 严禁在 WinForms on_closing UI 线程同步调用 window.evaluate_js('confirm(...)')，否则会引发 WebView2 死锁导致窗口关不掉！
        threading.Thread(target=app.shutdown, daemon=True).start()
        return True

    window.events.closing += on_closing
    result = {}

    def ui_selftest():
        time.sleep(2.5)
        try:
            result['dom'] = window.evaluate_js(
                "document.getElementById('statusText').textContent + '|' + document.querySelectorAll('.field').length"
                " + '|' + document.querySelectorAll('.manual .card').length + '|' + document.querySelectorAll('.step').length"
            )
            window.evaluate_js(
                "fetch('/api/state',{headers:{'X-Token':new URLSearchParams(location.search).get('t')}})"
                ".then(r=>r.json()).then(s=>{window.__st=JSON.stringify(s)}); 1"
            )
            time.sleep(0.6)
            result['api'] = window.evaluate_js('window.__st')
        except Exception as e:
            result['error'] = repr(e)
        window.destroy()

    if '--uitest' in argv:
        window.events.loaded += lambda: threading.Thread(target=ui_selftest, daemon=True).start()
    try:
        webview.start(gui='edgechromium', debug='--debug' in argv)
    except Exception as e:
        app.log(f'WebView2 窗口启动失败（{e}），切换至 Edge 应用窗打开', 'warn')
        _open_fallback_window(app.url)
        app.wait()
    app.shutdown()
    close_thread = threading.Thread(target=app.close, daemon=True)
    close_thread.start()
    close_thread.join(timeout=0.6)
    if '--uitest' in argv:
        print('UITEST', result, flush=True)
        return 0 if result.get('dom') and result.get('api') and 'error' not in result else 1
    # 确保 pythonnet / scrcpy 后台守护线程不会残留僵尸 pythonw.exe 进程
    os._exit(0)


def run_cli_headless(max_casts=None, port=None):
    """命令行无界面直连模式（供纯终端或基础版脚本复用）。"""
    import config
    import ld14_helper
    from capture import Capture
    from exit import EscMonitor
    from fish import Fish
    from runner import FishingRunner

    ld14_helper.ensure_adb_env()
    saved, _ = config.read()
    settings = saved if saved else config.default_settings()
    if port is not None:
        settings['port'] = int(port)

    fish = Fish(settings)
    cap = None
    runner = None
    esc = None
    try:
        cap = Capture(settings)
        cap.bind_callback(fish.update_frame)
        t0 = time.perf_counter()
        while 'region' not in settings and time.perf_counter() - t0 < 10:
            time.sleep(0.1)
        if 'region' not in settings:
            print('[提示] 已连接模拟器但未收到画面帧，请确认模拟器画面正常。')
            return 1
        runner = FishingRunner(settings, cap.get_client(), fish, log=print, max_casts=max_casts)
        esc = EscMonitor(settings, on_trigger=lambda: (print('\n[安全停止] 检测到 ESC，正在停止本轮...'), runner.stop()))
        esc.start()
        reason = runner.run()
        print(f'[结束] 本轮退出原因: {reason}')
        return 0
    finally:
        if esc is not None:
            esc.stop()
        fish.stop()
        if cap is not None:
            cap.quit()


def main(argv=None):
    _ensure_std_streams()
    _enable_dpi_awareness()
    argv = list(sys.argv[1:] if argv is None else argv)

    if '--selfcheck' in argv:
        import selfcheck
        return selfcheck.run()

    if '--selftest' in argv or '--self-test' in argv:
        import subprocess as _sp
        selftest_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'tools', 'selftest.py')
        return _sp.call([sys.executable, selftest_py])

    if '--env-check' in argv:
        import json
        import ld14_helper
        print(json.dumps(ld14_helper.get_ldplayer_status(), ensure_ascii=False, indent=2))
        return 0

    if '--cli' in argv:
        return run_cli_headless()

    try:
        return run(argv)
    except Exception as e:
        import traceback
        traceback.print_exc()
        _fatal(APP_NAME, f'程序启动失败：{e}')
        return 1


if __name__ == '__main__':
    sys.exit(main())
