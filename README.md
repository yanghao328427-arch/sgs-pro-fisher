# 三国杀钓鱼 Pro · 雷电14增强版

本工程以开源项目 [`nongwoluanlai/SGSFishing`](https://github.com/nongwoluanlai/SGSFishing)（MIT License）为躯干重构完善，针对本机 **Windows + Python 3.12 + 雷电模拟器14（`C:\leidian\LDPlayer14`、`1600x900` / 任意 16:9 分辨率）** 做了深度定制与缺陷修复。

## 核心架构（择优融合）

1. **完整继承 `SGSFishing` 实机验证核心算法**：
   - **上滑抛竿**与 **2 帧定时预测红心刺鱼**（[hook.py](hook.py)）：宽域定位左侧竖向「绿-红-绿」量条，跟踪金橙指针双向速度并预约 `fire_at` 精确命中中间红心（扣减鱼 20% 初始体力）。
   - **在线自学习点按张力控制器**（[tension.py](tension.py)）：按 `HSV V ≥ 195` 测量张力填充列并识别 `~0.80` 爆发暗针；首竿 `≤0.55s` 在线标定单次点击增益 `g`、衰减率 `d` 与链路延迟 `L`，统计在途点击防止超调断线，并通过 `AdaptiveCeiling` 跨竿自适应微调张力上限。
   - **遛鱼全套专属 QTE**（[fish.py](fish.py) / [runner.py](runner.py)）：自动识别摆竿黄标左右滑动、刺鱼爆发条满气上滑爆发、霍夫圆 + 8 键模板匹配（`上下左右 / 风火雷电`）斩杀连点。
   - **结算与自动换饵**（[result.py](result.py)）：区分上鱼 / 断线 / 脱钩三种结算，鱼饵耗尽自动点击列表首个「使用」切换鱼饵，支持定期清缓存与竹筹兑换。
2. **雷电14 与高分屏专项增强**：
   - **零配置连接雷电14**（[ld14_helper.py](ld14_helper.py)）：自动注入 `C:\leidian\LDPlayer14\adb.exe`，默认端口 `5555` 自动兼容 `emulator-5554` / `127.0.0.1:5555`（同时保留 MuMu 12 原生 `mumu_ipc` 支持）。
   - **高分屏触控坐标独立重映射**（[backends.py](backends.py) `_ScaledTouchControl`）：修复了原版在 `1600x900` / `1920x1080` 下将画面缩放至 `800x450` 后触控点击偏移的问题，任意 16:9 分辨率无需改小分辨率即可精准识别与点击。
   - **无门禁纯净 WebView2 桌面控制台**（[ui.py](ui.py) / [app.py](app.py) / `web/`）：移除了原版启动时的公众号口令弹窗与外链广告，新增 **【🚀 启动雷电14】** 一键拉起按钮、**【🎯 画面取点】** 鼠标直点拾取坐标以及 `Edge --app` 独立桌面窗口兜底。

## 启动与自检

- **桌面一键启动**：直接双击桌面快捷方式 `启动三国杀钓鱼Pro(雷电14版) - 快捷方式.lnk`（无命令行黑框残留）。
- **10 张实机录帧全量自检**：
  ```bat
  "C:\Users\Administrator\.gemini\antigravity\scratch\sgs-auto-fish\.venv\Scripts\python.exe" tools\selftest.py
  ```
- **环境与资源完整性自检**：
  ```bat
  "C:\Users\Administrator\.gemini\antigravity\scratch\sgs-auto-fish\.venv\Scripts\python.exe" app.py --selfcheck
  ```
