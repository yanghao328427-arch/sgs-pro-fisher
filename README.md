# 三国杀钓鱼 Pro（雷电14增强版）V2.2.2

本工程以开源项目 [`nongwoluanlai/SGSFishing`](https://github.com/nongwoluanlai/SGSFishing)（MIT License）为躯干深度重构完善，面向 **Windows + Python 3.12 + 雷电模拟器14（`C:\leidian\LDPlayer14`、任意 16:9 高分屏）** 打造实时视觉闭环自动化钓鱼系统。

## V2.2.2 核心特性与升级亮点

1. **多后端低延迟采集与高分屏双向对齐**（[capture.py](capture.py) / [backends.py](backends.py) / [ld14_helper.py](ld14_helper.py)）：
   - 雷电14 自动注入 `adb.exe` 并兼容 `emulator-5554` / `127.0.0.1:5555`，优先走 `scrcpy` 内部视频流（不抢桌面 DWM、支持切屏与后台挂机，默认关闭全局 ESC 防误停）；同时保留 MuMu 12 原生 `mumu_ipc` 与严格进程白名单的窗口直采兜底。
   - `_ScaledTouchControl` 精确重映射识别分辨率与物理触控分辨率，任意 16:9 高分屏（如 `1600x900`、`1920x1080`）均无需缩窗即可精准点击与滑动。
2. **抛竿实测校验 + 双翼指针识别与红心闭环校准**（[hook.py](hook.py) / [result.py](result.py) / [runner.py](runner.py)）：
   - 新增「抛竿」按钮模板识别（[assets/cast_btn.png](assets/cast_btn.png)），切场就绪后再上滑并在未触发时自动补抛；收紧青绿池水色域与色带高度过滤，杜绝未抛竿误触提竿。
   - 提竿量条支持**中央核心 + 两侧金翼独立定位**、单帧跳点抑制与起动静止帧剔除；通过 `fish.hook_sample` 原子帧快照 + `_PreciseTimer`（`<=20ms` 走 Windows 高精度 `time.sleep`）实现 **2ms 级红心正中预约**，并在提竿后被动观测指针末段停稳落点，按多竿可靠落点自动小幅闭环校准提竿延迟（保留用户 `hook_offset_ms` 手动微调）。
3. **在线自学习张力控制器与开局快速蓄力**（[tension.py](tension.py)）：
   - 在线回归单次点击增益 `g`、衰减率 `d` 与链路延迟 `L`，统计在途点击防超调断线；支持 `fast_ramp` 开局低张力快速蓄力，同时具备延迟突升保护与开局鱼外拉回落防锁死机制。
   - 爆发条满气（`>=0.98`）时自动抬升临时冲刺上限确保稳放爆发；跨竿通过 `AdaptiveCeiling` 自适应微调上限，仅明确上鱼/断线才调参，绝不因未知/稀有鱼卡误扣上限。
4. **全流程 QTE 与多阶段大鱼无缝接管**（[fish.py](fish.py) / [runner.py](runner.py)）：
   - 自动识别摆竿黄标左右滑、爆发上滑与全 8 键（`上下左右 / 风火雷电`）斩杀连点；支持斩杀窗口冻帧防重发、等待结算期间延迟斩杀（`start_kill`）与二次挣扎（`start_fish`）无缝续接。
   - 支持普通/稀有/史诗鱼卡彩色+灰度双通道结算识别、缺饵自动换饵、未知结算评分诊断与可选本机存图（`save_unknown`，默认关闭，最多保留 20 张）。
5. **无门禁本地 WebView2 桌面控制台**（[app.py](app.py) / [ui.py](ui.py) / `web/`）：
   - 移除了原版口令弹窗与外链广告，支持一键启动雷电14、实时画面取点、配置原子写入（防中断清空旧配置），并实时展示**预测红心数、实测红心率（含偏早/偏晚/未测悬停明细）、结算未知数与每小时上鱼数**。

## 启动与自检

- **桌面一键启动**：双击 `启动三国杀钓鱼Pro(雷电14版).bat` 或桌面快捷方式（无命令行黑框残留）。
- **核心与实机样本全量自检（107 项断言）**：
  ```bat
  python tools\selftest.py
  ```
- **V2.2 定时、并发采集与回归测试套件（29 项用例 / 60 子测试）**：
  ```bat
  python -m pytest tools\test_realtime.py tools\test_timing.py tools\test_upgrade.py
  ```
- **环境与资源完整性自检**：
  ```bat
  python app.py --selfcheck
  ```

## 致谢与许可

基于 [`nongwoluanlai/SGSFishing`](https://github.com/nongwoluanlai/SGSFishing) 二次开发，遵循原项目 [MIT License](LICENSE)。
