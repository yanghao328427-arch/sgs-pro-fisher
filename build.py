# -*- coding: utf-8 -*-
"""打包脚本：pyarmor 混淆 → PyInstaller 单文件 dist/SGSFishing.exe

用法（在 Fishing 目录下）:
    .venv\\Scripts\\python.exe build.py                  # 混淆 + 打包（无控制台窗口）
    .venv\\Scripts\\python.exe build.py --console       # 混淆 + 打包，带控制台（调试用）
    .venv\\Scripts\\python.exe build.py --no-obfuscate  # 只打包不混淆（调试用）

混淆后所有 import 都藏在密文里，PyInstaller 静态分析看不到，所以业务模块全部显式列为 hidden-import；
业务代码放在独立的 build/stage 目录里打包，避免被源码目录里的明文 .py 抢先匹配。
"""
import ast
import hashlib
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
APP_NAME = 'SGSFishing'
RUNTIME_PKG = 'pyarmor_runtime'          # 固定的运行时包名（pyarmor --prefix）
MODULES = ['app', 'backends', 'config', 'capture', 'control', 'coordinate', 'cv_utils', 'exit', 'fish', 'hook', 'manual',
           'result', 'runner', 'screen_utils', 'selfcheck', 'tension', 'ui']
# 需要整包收集的第三方依赖（带二进制 / 数据文件 / 需要专门的 hook）
COLLECT_ALL = ['adbutils', 'av', 'webview', 'oclock', 'cv2', 'numpy', 'yaml']
# 纯 Python 的本地内置包（业务代码里的 import 被混淆后分析不到，要显式收集子模块）
COLLECT_SUBMODULES = ['scrcpy']


def third_party_imports():
    """扫描业务源码里 import 的第三方顶层包名（混淆后 PyInstaller 分析不到 import，必须显式列出）"""
    found = set()
    local = set(MODULES) | {'scrcpy'}
    for m in MODULES:
        with open(os.path.join(ROOT, m + '.py'), 'r', encoding='utf-8') as f:
            tree = ast.parse(f.read())
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for n in names:
                top = n.split('.')[0]
                if top not in local and top not in sys.stdlib_module_names:
                    found.add(top)
    return sorted(found)


def run(cmd, cwd=None):
    print('>', ' '.join(cmd), flush=True)
    subprocess.run(cmd, cwd=cwd, check=True)


def stage_sources(stage, obfuscate):
    os.makedirs(stage, exist_ok=True)
    scripts = [os.path.join(ROOT, m + '.py') for m in MODULES]
    if obfuscate:
        pyarmor = os.path.join(ROOT, '.venv', 'Scripts', 'pyarmor.exe')
        run([pyarmor, 'gen', '-O', stage, '--prefix', RUNTIME_PKG] + scripts, cwd=ROOT)
    else:
        for s in scripts:
            shutil.copy2(s, stage)
    shutil.copytree(os.path.join(ROOT, 'scrcpy'), os.path.join(stage, 'scrcpy'), dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns('__pycache__'))
    for d in ('assets', 'web'):
        shutil.copytree(os.path.join(ROOT, d), os.path.join(stage, d), dirs_exist_ok=True)


def main():
    argv = sys.argv[1:]
    obfuscate = '--no-obfuscate' not in argv
    stage = os.path.join(ROOT, 'build', 'stage')
    if os.path.isdir(stage):
        shutil.rmtree(stage)
    stage_sources(stage, obfuscate)

    sep = ';' if os.name == 'nt' else ':'
    hidden = MODULES + [RUNTIME_PKG]
    args = [
        'app.py', f'--name={APP_NAME}', '--onefile', '--console' if '--console' in argv else '--windowed',
        '--clean', '--noconfirm', '--noupx', f'--icon={os.path.join(stage, "assets", "app.ico")}',
        f'--add-data={os.path.join(stage, "assets")}{sep}assets',
        f'--add-data={os.path.join(stage, "web")}{sep}web',
        f'--add-data={os.path.join(stage, "scrcpy", "scrcpy-server.jar")}{sep}scrcpy',
    ]
    for pkg in COLLECT_ALL + ([RUNTIME_PKG] if obfuscate else []):
        args.append(f'--collect-all={pkg}')
    for pkg in COLLECT_SUBMODULES:
        args.append(f'--collect-submodules={pkg}')
    third = third_party_imports()
    print('业务代码用到的第三方包:', third)
    for mod in hidden + third:
        args.append(f'--hidden-import={mod}')
    dist = os.path.join(ROOT, 'dist')
    args += [f'--distpath={dist}', f'--workpath={os.path.join(ROOT, "build", "pyi")}',
             f'--specpath={os.path.join(ROOT, "build", "pyi")}']
    import PyInstaller.__main__
    run([sys.executable, '-m', 'PyInstaller'] + args, cwd=stage)
    shutil.rmtree(stage, ignore_errors=True)

    exe = os.path.join(dist, APP_NAME + ('.exe' if os.name == 'nt' else ''))
    h = hashlib.sha256()
    with open(exe, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    print()
    print('=' * 60)
    print(f'打包完成（{"已混淆" if obfuscate else "未混淆"}）: {exe}')
    print(f'大小: {os.path.getsize(exe) / 1024 / 1024:.1f} MB   sha256: {h.hexdigest()}')
    print('=' * 60)


if __name__ == '__main__':
    main()
