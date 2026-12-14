# -*- coding: utf-8 -*-
"""雷电模拟器14 / 9 环境自动发现、ADB 路径自动注入、emulator-5554 智能匹配与一键拉起工具。"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import List, Optional, Tuple

try:
    import winreg
except Exception:  # pragma: no cover
    winreg = None  # type: ignore[assignment]

CANDIDATE_LD_DIRS = (
    r"C:\leidian\LDPlayer14",
    r"D:\leidian\LDPlayer14",
    r"E:\leidian\LDPlayer14",
    r"E:\leidian\LDPlayer9",
    r"C:\leidian\LDPlayer9",
    r"D:\leidian\LDPlayer9",
)

SHORTCUT_HINTS = (
    r"C:\Users\Administrator\Desktop\雷电模拟器14.lnk",
    r"E:\save\Desktop\雷电模拟器14.lnk",
    r"E:\save\Desktop\雷电模拟器9.lnk",
)


def _resolve_lnk(lnk_path: str) -> Optional[str]:
    if not os.path.isfile(lnk_path):
        return None
    try:
        raw = Path(lnk_path).read_bytes()
        for m in re.findall(rb"[A-Za-z]:\\[^\x00-\x1f\"<>|?*]+\.exe", raw):
            s = m.decode("gbk", errors="ignore")
            if "leidian" in s.lower() or "ldplayer" in s.lower() or "dnplayer" in s.lower():
                return s
    except Exception:
        pass
    return None


def find_ldplayer_dirs() -> List[str]:
    """按优先级搜索本机所有雷电模拟器14 / 9 安装目录。"""
    dirs: List[str] = []
    seen = set()

    def _add(p: Optional[str]) -> None:
        if not p:
            return
        norm = os.path.normpath(p)
        low = norm.lower()
        if low not in seen and os.path.isdir(norm):
            seen.add(low)
            dirs.append(norm)

    for sc in SHORTCUT_HINTS:
        target = _resolve_lnk(sc)
        if target:
            _add(os.path.dirname(target))

    if winreg is not None:
        for sk in (
            r"Software\leidian\LDPlayer14",
            r"Software\leidian\LDPlayer9",
            r"Software\leidian\LDPlayer64",
        ):
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    with winreg.OpenKey(hive, sk) as key:
                        val, _ = winreg.QueryValueEx(key, "InstallDir")
                        if val:
                            _add(str(val))
                except Exception:
                    continue

    for d in CANDIDATE_LD_DIRS:
        _add(d)

    return dirs


def ensure_adb_env() -> Optional[str]:
    """确保 adbutils 能找到本机模拟器自带的 adb.exe（如 C:\\leidian\\LDPlayer14\\adb.exe）。"""
    existing = os.environ.get("ADBUTILS_ADB_PATH")
    if existing and os.path.isfile(existing):
        return existing

    which_adb = shutil.which("adb")
    if which_adb and os.path.isfile(which_adb):
        os.environ["ADBUTILS_ADB_PATH"] = which_adb
        return which_adb

    for d in find_ldplayer_dirs():
        cand = os.path.join(d, "adb.exe")
        if os.path.isfile(cand):
            os.environ["ADBUTILS_ADB_PATH"] = cand
            # 同时加入当前进程 PATH，方便子模块调用
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
            return cand

    sdk_adb = os.path.join(
        os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk", "platform-tools", "adb.exe"
    )
    if os.path.isfile(sdk_adb):
        os.environ["ADBUTILS_ADB_PATH"] = sdk_adb
        return sdk_adb
    return None


def get_ldplayer_status() -> dict:
    """获取雷电14安装目录、adb路径、共享目录及在线 ADB 设备信息，供前端展示。"""
    adb_exe = ensure_adb_env()
    ld_dirs = find_ldplayer_dirs()
    ld_dir = ld_dirs[0] if ld_dirs else ""
    dnplayer = os.path.join(ld_dir, "dnplayer.exe") if ld_dir else ""
    ldconsole = os.path.join(ld_dir, "ldconsole.exe") if ld_dir else ""
    shared_dir = r"E:\save\leidian14" if os.path.isdir(r"E:\save\leidian14") else ""

    online_serials: List[str] = []
    if adb_exe:
        try:
            from adbutils import adb
            online_serials = [d.serial for d in adb.device_list()]
        except Exception:
            pass

    return {
        "ld_dir": ld_dir,
        "adb_exe": adb_exe or "",
        "can_launch": bool((dnplayer and os.path.isfile(dnplayer)) or (ldconsole and os.path.isfile(ldconsole))),
        "shared_dir": shared_dir,
        "online_serials": online_serials,
    }


def launch_ldplayer(index: int = 0) -> Tuple[bool, str]:
    """一键拉起雷电模拟器14（默认实例 0）。"""
    ld_dirs = find_ldplayer_dirs()
    if not ld_dirs:
        return False, "未找到雷电模拟器14安装目录（如 C:\\leidian\\LDPlayer14）"
    ld_dir = ld_dirs[0]
    ldconsole = os.path.join(ld_dir, "ldconsole.exe")
    dnplayer = os.path.join(ld_dir, "dnplayer.exe")
    try:
        if os.path.isfile(ldconsole):
            subprocess.Popen([ldconsole, "launch", "--index", str(index)], cwd=ld_dir)
            return True, f"已通过 ldconsole 发送启动指令（实例 #{index}）"
        if os.path.isfile(dnplayer):
            subprocess.Popen([dnplayer, f"index={index}"], cwd=ld_dir)
            return True, f"已启动 dnplayer.exe（实例 #{index}）"
    except Exception as exc:
        return False, f"启动失败：{exc}"
    return False, "雷电目录下缺少 ldconsole.exe / dnplayer.exe"


def query_physical_resolution(device) -> Optional[Tuple[int, int]]:
    """通过 `wm size` 查询模拟器真实物理横屏分辨率（如 1600x900）。"""
    try:
        out = device.shell("wm size")
        m = re.search(r"(\d+)\s*x\s*(\d+)", str(out))
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            # 阿超钓鱼为横屏场景：宽 >= 高
            return (max(a, b), min(a, b))
    except Exception:
        pass
    return None


def resolve_adb_device(ip: str, port: int, timeout: float = 15.0):
    """兼容雷电14 `emulator-5554`、`127.0.0.1:5555` 及 MuMu `127.0.0.1:16384/7555` 的智能设备解析。"""
    ensure_adb_env()
    from adbutils import AdbError, adb

    port = int(port)
    target = f"{ip}:{port}"

    # 针对小于 1024 的测试端口（如 selftest 中的 port=1），严格走原连接失败测试路径，绝不误绑在线真模拟器
    if port <= 1024:
        try:
            adb.connect(target, timeout=2.0)
        except Exception as exc:
            raise ConnectionError(f"无法连接模拟器 {target} ({exc})")
        for d in adb.device_list():
            if d.serial == target:
                return d
        raise ConnectionError(f"模拟器连接出错: 未找到设备 {target}，请检查端口 port")

    # 雷电端口映射关系：TCP 5555 <-> emulator-5554，5557 <-> emulator-5556
    equiv_emulator = f"emulator-{port - 1}" if (5555 <= port <= 5685 and port % 2 == 1) else ""

    def _match_online():
        devs = adb.device_list()
        for d in devs:
            if d.serial == target:
                return d
        if equiv_emulator:
            for d in devs:
                if d.serial == equiv_emulator:
                    return d
        # 若用户保持默认常用端口（5555 / 7555 / 16384）且当前恰好只有 1 台在线模拟器，直接智能绑定
        if len(devs) == 1 and port in (5555, 7555, 16384):
            return devs[0]
        return None

    # 1) 先无损检查已在线列表（避免对 emulator-5554 误调 disconnect）
    found = _match_online()
    if found is not None:
        return found

    # 2) 尝试主动 TCP connect
    start = time.perf_counter()
    try:
        adb.connect(target, timeout=3.0)
    except AdbError:
        pass
    except Exception:
        pass

    while time.perf_counter() - start < timeout:
        found = _match_online()
        if found is not None:
            return found
        time.sleep(0.35)

    raise ConnectionError(
        f"无法连接模拟器 {target}（也未检测到在线的雷电 {equiv_emulator or 'emulator-5554'}），请确认雷电模拟器14已启动并开启 ADB 调试"
    )
