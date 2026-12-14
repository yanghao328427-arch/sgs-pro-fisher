# -*- coding: utf-8 -*-
"""配置：默认值、参数元数据、读取与保存。纯 Python，不依赖任何界面库。

FIELDS 是界面设置表单的唯一数据源：(分组, 键, 标题, 默认值, 最小值, 最大值, 步长, 说明)。
"""
import copy
import tempfile
import os

import yaml

CONFIG_FILE_NAME = 'multi_fishing_config.yaml'

GROUPS = [
    ('connect', '连接'),
    ('tension', '张力控制'),
    ('timing', '节奏'),
    ('vision', '识别'),
    ('misc', '其它'),
    ('advanced', '高级参数'),
]

FIELDS = [
    ('misc', 'save_unknown', '保存未知结算画面', False, None, None, None,
     '仅保存在本机 %LOCALAPPDATA%\\SGSFishingPro\\unknown，最多保留 20 张模拟器画面，可能含游戏昵称'),
    ('connect', 'port', '模拟器端口 (ADB)', 5555, 1, 65535, 1,
     '雷电14 默认 5555（自动兼容 emulator-5554，多开顺延 5557/5559）；MuMu 一般为 16384 或 7555'),
    ('connect', 'capture_mode', '采集方式', 'auto', None, None, None,
     '自动择优（推荐）：雷电14 优先走 scrcpy 内部视频流（不抢桌面 DWM 零卡顿、支持最小化），MuMu 12 优先走原生 IPC'),
    ('tension', 'progress_tracking', '张力上限', 0.85, 0.55, 0.95, 0.01,
     '自动调参允许到达的最高张力。断线点约 0.95，建议不超过 0.85；自动调参从 0.84 起步逐竿微调，封顶 0.88'),
    ('tension', 'burst_force', '爆发张力', 0.80, 0.0, 1.0, 0.01,
     '张力条竖针（爆发点）处可触发爆发，脚本会自动识别竖针，识别不到时才用这个值'),
    ('tension', 'fast_ramp', '开局快速蓄力', True, None, None, None,
     '仅在开局低张力且画面稳定时缩短收线间隔，接近目标自动恢复常规节奏，不提高张力上限'),
    ('tension', 'auto_tune', '自动调参', True, None, None, None,
     '按每竿结果自动微调张力上限，并把学到的延迟、增益保存到配置文件'),
    ('timing', 'hook_offset_ms', '提竿微调 (毫秒)', 0, -120, 120, 5,
     '自动调参按多竿可靠落点小幅校准；若还想手动微调：偏早填负值，偏晚填正值'),
    ('timing', 'delay_s', '提竿备用延时 (秒)', 6, 1, 15, 0.1,
     '没识别到提竿量条时，抛竿后等待这么多秒再提竿（正常情况下用不到）'),
    ('timing', 'esc_ms', 'ESC 检测间隔 (秒)', 0.05, 0.01, 1.0, 0.01,
     '仅在开启「全局 ESC 停止」时生效'),
    ('misc', 'global_esc_stop', '全局 ESC 停止', False, None, None, None,
     '默认关闭：切屏用微信/打游戏时按 ESC 绝不误停钓鱼；关闭后需点界面「停止」或在钓鱼窗口内按 ESC 停止'),
    ('timing', 'fish_wait', '两竿间隔 (秒)', 1.2, 0.3, 10, 0.1, '钓完一竿到开始下一竿之间的额外缓冲（结算切场已改为动态秒切）'),
    ('timing', 'cap_fps', '检测帧率 (fps)', 30, 10, 120, 1, '推荐 30（低占用零卡顿，配合 2 帧定时预测足以毫秒级扎中红心）'),
    ('vision', 'detect_conf', '斩杀检测置信度', 0.65, 0.0, 1.0, 0.05,
     '斩杀界面方向按钮的模板匹配阈值，按错按钮可以 0.05 为步进调高'),
    ('misc', 'conversion', '自动兑换竹筹', False, None, None, None,
     '钓完鱼饵自动兑换竹筹；自己兑换过的账号不要开，会花银币'),
    ('misc', 'auto_switch_bait', '鱼饵用完自动切换', True, None, None, None,
     '鱼饵用完时自动改用鱼饵列表里的第一种；关闭则停止并提示'),
    ('misc', 'perf_mode', '老旧设备省电模式', False, None, None, None,
     '钓鱼运行期间暂停界面实时预览图编码，边打大型游戏边后台挂机时建议开启'),
    ('misc', 'debug', '调试窗口', False, None, None, None, '弹出 OpenCV 实时画面并标出张力识别区域，用于排查识别问题'),
    ('misc', 'load_save', '启动时自动加载配置', True, None, None, None, '启动时自动读取已保存的参数与跨竿学习到的张力模型'),
    ('advanced', 'clear_cache', '清除缓存：每几竿重进', 40, 5, 100, 1, '配合「启用清除缓存」：长时挂机每钓这么多竿退出钓鱼界面再重新进入'),
    ('advanced', 'clear_cache_switch', '启用清除缓存', False, None, None, None, ''),
    ('advanced', 'fish', '抛竿 / 开始钓鱼', [0.8083, 0.8375], 0, 1, 0.0001, '画面上的相对位置 (x, y)，仅适配 16:9 的 800x450'),
    ('advanced', 'click', '收线 / 提竿', [0.8483, 0.8075], 0, 1, 0.0001, ''),
    ('advanced', 'back', '返回', [0.95, 0.1], 0, 1, 0.0001, ''),
    ('advanced', 'bai_shi', '百市闲趣', [0.1625, 0.5], 0, 1, 0.0001, ''),
    ('advanced', 'cy_tl', '爆发进度 左上', [0.29, 0.14], 0, 1, 0.0001, ''),
    ('advanced', 'cy_br', '爆发进度 右下', [0.71, 0.1667], 0, 1, 0.0001, ''),
    ('advanced', 'process_tl', '张力条 左上', [0.31, 0.06], 0, 1, 0.0001, ''),
    ('advanced', 'process_br', '张力条 右下', [0.695, 0.133], 0, 1, 0.0001, ''),
    ('advanced', 'kill_tl', '斩杀区 左上', [0.1625, 0.1111], 0, 1, 0.0001, ''),
    ('advanced', 'kill_br', '斩杀区 右下', [0.8375, 0.2889], 0, 1, 0.0001, ''),
    ('advanced', 'up', '斩杀按钮 上', [0.1854, 0.6111], 0, 1, 0.0001, ''),
    ('advanced', 'down', '斩杀按钮 下', [0.1854, 0.8479], 0, 1, 0.0001, ''),
    ('advanced', 'left', '斩杀按钮 左', [0.1124, 0.7347], 0, 1, 0.0001, ''),
    ('advanced', 'right', '斩杀按钮 右', [0.2584, 0.7347], 0, 1, 0.0001, ''),
    ('advanced', 'wind', '斩杀按钮 风', [0.809, 0.6121], 0, 1, 0.0001, ''),
    ('advanced', 'fire', '斩杀按钮 火', [0.7416, 0.7347], 0, 1, 0.0001, ''),
    ('advanced', 'thunder', '斩杀按钮 雷', [0.809, 0.8479], 0, 1, 0.0001, ''),
    ('advanced', 'electricity', '斩杀按钮 电', [0.8764, 0.7347], 0, 1, 0.0001, ''),
    ('advanced', 'cm', '兑换 竹筹', [0.75, 0.2667], 0, 1, 0.0001, ''),
    ('advanced', 'cm_good', '兑换 好物', [0.375, 0.1778], 0, 1, 0.0001, ''),
    ('advanced', 'cm_bamboo', '兑换 竹筹商品', [0.2688, 0.5111], 0, 1, 0.0001, ''),
    ('advanced', 'cm_bamboo_add', '兑换 加号', [0.65, 0.5111], 0, 1, 0.0001, ''),
    ('advanced', 'cm_bamboo_purchase', '兑换 购买', [0.5063, 0.6556], 0, 1, 0.0001, ''),
    ('advanced', 'cm_bamboo_purchase_confirm', '兑换 确认', [0.5875, 0.6222], 0, 1, 0.0001, ''),
]

# 不在界面上展示、但运行需要的固定项
HIDDEN_DEFAULTS = {'ip': '127.0.0.1'}

# 下拉单选项元数据
SELECT_OPTIONS = {
    'capture_mode': [
        ('auto', '自动择优（推荐）'),
        ('mumu_ipc', 'MuMu 原生直采（极速）'),
        ('window', '窗口直采（通用多模拟器）'),
        ('scrcpy', 'scrcpy 视频流（真机/后台）'),
    ],
}

FIELD_KEYS = [f[1] for f in FIELDS]
FIELD_TYPES = {
    f[1]: ('select' if f[1] in SELECT_OPTIONS else 'bool' if isinstance(f[3], bool) else 'point' if isinstance(f[3], list) else 'number')
    for f in FIELDS
}


def default_settings():
    """返回一份默认配置（深拷贝）"""
    data = dict(HIDDEN_DEFAULTS)
    for f in FIELDS:
        data[f[1]] = copy.deepcopy(f[3])
    return data


def field_meta():
    """给界面用的参数元数据"""
    return {'groups': GROUPS, 'fields': [
        {'group': g, 'key': k, 'label': label, 'default': default, 'min': lo, 'max': hi, 'step': step, 'help': help_,
         'type': FIELD_TYPES[k],
         **({'options': [{'value': v, 'label': t} for v, t in SELECT_OPTIONS[k]]} if k in SELECT_OPTIONS else {})}
        for g, k, label, default, lo, hi, step, help_ in FIELDS]}


def _coerce(key, value):
    """把配置文件/界面传来的值转成正确类型，类型不对时返回 None"""
    kind = FIELD_TYPES.get(key)
    try:
        if kind == 'select':
            val = str(value).strip()
            valid = {v for v, _ in SELECT_OPTIONS[key]}
            return val if val in valid else None
        if kind == 'number':
            v = float(value)
            if int(float(value)) == v:
                default = default_settings()[key]
                v = int(v) if isinstance(default, int) else v
            return v
        if kind == 'bool':
            if isinstance(value, str):
                return value.strip().lower() in ('1', 'true', 'yes', 'on')
            return bool(value)
        if kind == 'point':
            if not isinstance(value, (list, tuple)) or len(value) != 2:
                return None
            return [float(value[0]), float(value[1])]
    except (TypeError, ValueError):
        return None
    return None


def sanitize(settings):
    """只保留认识的字段并修正类型；adaptive 单独处理"""
    out = default_settings()
    adaptive = None
    for key, value in (settings or {}).items():
        if key == 'adaptive':
            if isinstance(value, dict):
                adaptive = {k: float(v) for k, v in value.items() if k in ('ceiling', 'g', 'd', 'L', 'L_mean', 'hook_lat', 'hook_rev')}
            continue
        if key not in FIELD_TYPES:
            continue
        v = _coerce(key, value)
        if v is not None:
            out[key] = v
    if adaptive:
        out['adaptive'] = adaptive
    return out


def config_path():
    return os.environ.get('FISHING_CONFIG') or os.path.join(os.path.expanduser('~'), 'Documents', CONFIG_FILE_NAME)


def read(path=None):
    """读取配置文件，返回 (settings 或 None, 错误信息或 None)"""
    path = path or config_path()
    try:
        if not os.path.exists(path):
            return None, None
        with open(path, 'r', encoding='utf-8') as f:
            data = yaml.safe_load(f)
        if not data:
            return None, None
        if not isinstance(data, dict):
            return None, '配置文件格式不正确'
        return sanitize(data), None
    except Exception as e:  # noqa: BLE001
        return None, str(e)


def write(settings, path=None):
    path = path or config_path()
    data = sanitize(settings)
    ordered = dict(HIDDEN_DEFAULTS)
    for f in FIELDS:
        ordered[f[1]] = data[f[1]]
    if 'adaptive' in data:
        ordered['adaptive'] = data['adaptive']
    # 同目录写完再替换，避免写入中断清空旧配置。
    tmp = None
    try:
        with tempfile.NamedTemporaryFile('w', dir=os.path.dirname(os.path.abspath(path)),
                                         encoding='utf-8', delete=False) as f:
            tmp = f.name
            yaml.dump(ordered, f, allow_unicode=True, sort_keys=False)
        os.replace(tmp, path)
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)
    return path
