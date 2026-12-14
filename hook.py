# -*- coding: utf-8 -*-
"""提竿时机识别（V1.3.0：2 帧定时预测开火 + 跨画质宽容阈值）。

咬钩后画面偏左区域出现一条竖向量条，金橙色指针在量条内上下匀速移动：
- 中间红橙段为「完美刺鱼（鱼初始体力 -20%）」；
- 上下两段绿色为「精彩刺鱼（鱼初始体力 -10%）」；
- 整段「绿-红-绿」为连续有效命中区，灰色轨道为脱钩/差区。

改进要点：
1. 在宽横向区间 [0.12w, 0.52w] 内自动定位量条，并返回精确 X 坐标供界面精准叠加；
2. 兼容不同显卡/渲染器（Vulkan/DX/OpenGL）、Limited RGB、H.264 压缩与高分屏；
3. 支持 2 帧起速估计 + 精确未来时刻定时开火（fire_at），即使老旧设备只有 8~12fps 也能毫秒级命中红心；
4. 双向跟踪（下行 & 回弹上行），指针被遮挡/漏检时按开条后 0.60s 兜底提竿。
"""
from statistics import median

import cv2
import numpy as np

# 宽域搜索范围（相对画面尺寸）
SEARCH_X0, SEARCH_X1 = 0.12, 0.52
SEARCH_Y0, SEARCH_Y1 = 0.18, 0.85


def _runs(rows, gap=2, min_len=4):
    """把行号合并成连续段 [(起, 止), ...]"""
    out, start, prev = [], None, None
    for r in rows:
        if start is None:
            start = prev = r
            continue
        if r - prev > gap:
            if prev - start + 1 >= min_len:
                out.append((start, prev))
            start = r
        prev = r
    if start is not None and prev - start + 1 >= min_len:
        out.append((start, prev))
    return out


def read_gauge_detail(frame):
    """自动定位并读取提竿量条。

    返回 (pointer_y 或 None, [(上绿顶, 上绿底), (下绿顶, 下绿底)], (x0, x1) 或 None)。
    未检测到量条时返回 (None, [], None)。
    """
    if frame is None or frame.ndim != 3:
        return None, [], None
    orig_h, orig_w = frame.shape[:2]
    scale = 1.0
    work = frame
    if orig_w > 960:
        scale = 800.0 / orig_w
        work = cv2.resize(frame, (800, max(1, int(round(orig_h * scale)))), interpolation=cv2.INTER_AREA)

    h, w = work.shape[:2]
    sx0, sx1 = int(round(w * SEARCH_X0)), int(round(w * SEARCH_X1))
    sy0, sy1 = int(round(h * SEARCH_Y0)), int(round(h * SEARCH_Y1))
    roi = work[sy0:sy1, sx0:sx1]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    hue, sat, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]

    # 放宽色偏/亮度容差，兼容 Vulkan/DX/OpenGL 渲染器、HDR/Limited RGB 与 H.264 压缩；
    # 绿区上限收紧至 H<=90 / S>=65，避免把青绿色池水误当提竿量条绿区
    green = (hue >= 50) & (hue <= 90) & (sat >= 65) & (val >= 105)
    red = ((hue <= 14) | (hue >= 168)) & (sat >= 80) & (val >= 105)
    gray = (hue >= 6) & (hue <= 42) & (sat >= 8) & (sat <= 95) & (val >= 95) & (val <= 215)

    gh = sy1 - sy0
    min_g = max(4, int(0.026 * h))
    min_r = max(3, int(0.015 * h))
    col_g = green.sum(axis=0)
    col_r = red.sum(axis=0)
    col_body = (gray | green | red).mean(axis=0)

    min_w = max(3, int(0.006 * w))
    max_w = max(14, int(0.045 * w))
    cand_cols = np.where((col_g >= min_g) & (col_r >= min_r) & (col_body >= 0.42))[0]
    if len(cand_cols) < min_w:
        return None, [], None

    best = None
    vgap = max(2, int(0.006 * h))
    for c0, c1 in _runs(cand_cols.tolist(), gap=2, min_len=min_w):
        cw = c1 - c0 + 1
        if cw > max_w:
            continue
        sub_r = red[:, c0:c1 + 1].mean(axis=1) >= 0.42
        sub_g = green[:, c0:c1 + 1].mean(axis=1) >= 0.42
        r_runs = _runs(np.where(sub_r)[0].tolist(), gap=vgap, min_len=max(3, int(0.015 * h)))
        g_runs = [g for g in _runs(np.where(sub_g)[0].tolist(), gap=vgap, min_len=max(3, int(0.013 * h)))
                  if (g[1] - g[0] + 1) <= int(0.18 * h)]
        if not r_runs or not g_runs:
            continue
        r_best = max(r_runs, key=lambda x: x[1] - x[0])
        r0, r1 = r_best
        if r1 - r0 + 1 > int(0.24 * h):
            continue
        adj_g = [g for g in g_runs if abs(g[1] - r0) <= int(0.04 * h) or abs(g[0] - r1) <= int(0.04 * h)]
        if not adj_g:
            continue
        top_c = min(r0, min(g[0] for g in adj_g))
        bot_c = max(r1, max(g[1] for g in adj_g))
        if (bot_c - top_c + 1) > int(0.42 * h):
            continue
        above_gray = gray[:max(1, top_c), c0:c1 + 1].mean() if top_c > int(0.06 * h) else 0.0
        below_gray = gray[min(gh - 1, bot_c + 1):, c0:c1 + 1].mean() if gh - bot_c > int(0.06 * h) else 0.0
        if max(above_gray, below_gray) < 0.25 or (above_gray + below_gray) < 0.38:
            continue
        score = float(col_body[c0:c1 + 1].mean()) * cw
        if best is None or score > best[0]:
            best = (score, c0, c1, adj_g, r_best)

    if best is None:
        return None, [], None

    _, c0, c1, adj_g, (r0, r1) = best
    top_gs = [g for g in adj_g if g[1] <= r0 + int(0.03 * h)]
    bot_gs = [g for g in adj_g if g[0] >= r1 - int(0.03 * h)]
    t0 = sy0 + (min(g[0] for g in top_gs) if top_gs else r0)
    t1 = sy0 + (max(g[1] for g in top_gs) if top_gs else r0)
    b0 = sy0 + (min(g[0] for g in bot_gs) if bot_gs else r1)
    b1 = sy0 + (max(g[1] for g in bot_gs) if bot_gs else r1)

    cw = c1 - c0 + 1
    p_hue = hue[:, c0:c1 + 1]
    p_sat = sat[:, c0:c1 + 1]
    p_val = val[:, c0:c1 + 1]
    # 金黄色指针：与红心区分离，放宽 V≥180 / S≥70 兼容低码率与暗色屏
    core = (p_hue >= 12) & (p_hue <= 34) & (p_sat >= 70) & (p_val >= 180)
    need = max(2, cw * 0.45)
    prows = np.where(core.sum(axis=1) >= need)[0]
    pointer = None
    max_span = max(7, int(0.030 * h))
    # 红绿交界的单行压缩色和搜索顶端截断的金色装饰不是指针。
    pruns = [r for r in _runs(prows.tolist(), gap=1, min_len=2)
             if 0 < r[0] and r[1] < gh-1 and r[1] - r[0] <= max_span]
    if pruns:
        pr = max(pruns, key=lambda r: float(p_val[r[0]:r[1] + 1].mean()))
        pointer = (sy0 + 0.5 * (pr[0] + pr[1])) / scale

    # 指针横跨轨道，两侧同时亮起。即使中央被红/绿底色覆盖，仍可独立定位。
    wing = max(2, round(cw * 0.50))
    if pointer is None and c0 >= wing and c1 + wing < hue.shape[1]:
        wings = (slice(c0-wing, c0), slice(c1+1, c1+1+wing))
        gold = (hue >= 9) & (hue <= 38) & (sat >= 48) & (val >= 140)
        both = np.minimum(*(gold[:, sl].mean(axis=1) for sl in wings))
        light = np.minimum(*(val[:, sl].mean(axis=1) for sl in wings))
        # 局部亮度差过滤静止装饰。量条位置与指针宽度随分辨率缩放。
        pad = max(3, round(h*0.016))
        peak = light - np.maximum(np.roll(light,pad),np.roll(light,-pad))
        rows = np.where((both >= 0.55) & (peak >= 27))[0]
        runs = [(i,j) for i,j in _runs(rows.tolist(),gap=1,min_len=2)
                if i >= pad and j < gh-pad and j-i <= max_span]
        if runs:
            i,j = max(runs,key=lambda ij: float(peak[ij[0]:ij[1]+1].mean()))
            pointer = (sy0+(i+j)*0.5)/scale

    inv = 1.0 / scale
    zones = [(int(round(t0 * inv)), int(round(t1 * inv))), (int(round(b0 * inv)), int(round(b1 * inv)))]
    x_span = (int(round((sx0 + c0) * inv)), int(round((sx0 + c1) * inv)))
    return pointer, zones, x_span


def read_gauge(frame):
    """兼容旧接口：返回 (pointer_y 或 None, [(上绿顶, 上绿底), (下绿顶, 下绿底)])"""
    ptr, zones, _ = read_gauge_detail(frame)
    return ptr, zones


class HookTracker:
    """跟踪量条指针，瞄准中间红心区（完美刺鱼 -20%）并支持 2 帧定时开火。

    用法：
    - 每来一帧调用 feed(t_frame, pointer, zones, height)：
      返回非空字符串表示立刻提竿；返回 '' 时可检查 due(now) 实现低帧率下的毫秒级定时开火。
    """

    def __init__(self, latency=0.095):
        self.latency = float(latency)
        self.reset()

    def reset(self):
        self.zone_history = []
        self.observations = []
        self.rejected = None
        self.track = []          # (帧时刻, 指针 y)
        self.seen = False
        self.gauge_first_t = None
        self.fixed_zones = None  # 锁定指针未遮挡彩区时的干净绿红区坐标
        self.missing = 0
        self.last_speed = None
        self.fire_at = None      # 预测的精准开火时刻（perf_counter）
        self.fire_reason = ''
        self.last_snap = None    # 最近一次有效红心预测快照，供提竿后实测落点闭环校准

    def summary(self, now):
        if not self.observations:
            return '未见量条'
        points = [(t,p) for t,p in self.observations if p is not None]
        start = self.gauge_first_t
        red = f'{self.fixed_zones[0][1]}~{self.fixed_zones[1][0]}' if self.fixed_zones else '未定'
        trajectory = ','.join(f'{(t-start)*1000:.0f}/{p:.1f}' for t,p in points[-12:])
        speed = f'{self.last_speed:+.0f}px/s' if self.last_speed is not None else '未定'
        return (f'指针 {len(points)}/{len(self.observations)} 帧，速度 {speed}，'
                f'红区 {red}，'
                f'点击 {(now-start)*1000:.0f}ms，轨迹(ms/y) {trajectory or "无"}')

    def snapshot(self):
        return dict(self.last_snap) if self.last_snap else None

    def due(self, now):
        """低帧率定时触发：到达预测开火时刻即返回决策字符串，否则返回 ''"""
        if self.fire_at is not None and now >= self.fire_at:
            reason = self.fire_reason or 'perfect'
            self.fire_at = None
            return reason
        return ''

    def _estimate_speed(self, scale):
        """2 帧起估速，多帧平滑；自动识别下行与触底折返上行"""
        n = len(self.track)
        if n < 2:
            return 250.0 * scale if self.last_speed is None else self.last_speed
        # 检测是否刚发生折返（最近两步反向）
        if n >= 3:
            dy_prev = self.track[-2][1] - self.track[-3][1]
            dy_last = self.track[-1][1] - self.track[-2][1]
            if dy_prev * dy_last < 0 and abs(dy_last) >= 3.0 * scale:
                self.last_speed = self.fire_at = None
                self.track = self.track[-2:]
                n = 2
        # 用间隔足够的帧对取中值，避免相邻帧的到达抖动和重复帧放大速度。
        window = self.track
        min_dt = 0.065 if window[-1][0] - window[0][0] >= 0.09 else 0.025
        slopes = [(y1-y0)/(t1-t0) for i,(t0,y0) in enumerate(window)
                  for t1,y1 in window[i+1:] if t1-t0 >= min_dt and abs(y1-y0) >= 2.5*scale]
        if slopes:
            spd = median(slopes)
            if 70*scale <= abs(spd) <= 660*scale:
                if self.last_speed is not None and self.last_speed * spd > 0:
                    spd = 0.35*self.last_speed + 0.65*spd
                self.last_speed = spd
        return self.last_speed

    def feed(self, t_frame, pointer, zones, height):
        if zones or self.gauge_first_t is not None:
            self.observations.append((t_frame, pointer))
            self.observations = self.observations[-48:]
        if zones and self.gauge_first_t is None:
            self.gauge_first_t = t_frame
        scale = height / 448.0
        if zones and len(zones) >= 2:
            (a,b),(c,d) = zones[:2]
            # 指针挡住色条时，绿色端点会移位。只用未遮挡的完整量条修正边界。
            # read_gauge_detail 只看清一侧绿区时，另一侧用红区端点代替（零宽）。
            # 允许使用可见红区；不让单侧数据覆盖已锁定的完整边界。
            if a <= b < c <= d and (a < b or c < d) and 4*scale <= c-b <= 0.22*height:
                if self.fixed_zones is None:
                    self.fixed_zones = zones
                if a < b and c < d and (pointer is None or pointer < a-8*scale or pointer > d+8*scale):
                    self.zone_history = (self.zone_history + [(a,b,c,d)])[-5:]
                    p,q,r,u = (median(col) for col in zip(*self.zone_history))
                    self.fixed_zones = [(p,q),(r,u)]
        if pointer is None:
            if self.seen:
                self.missing += 1
                if self.last_speed is None and zones:
                    return ''
                if self.missing >= (5 if zones else 3):
                    self.fire_at = None
                    return 'gone'
                return ''
            if self.gauge_first_t is not None and zones and t_frame - self.gauge_first_t >= 1.10:
                return 'gauge_timer'
            return ''

        self.seen = True
        self.missing = 0
        use_zones = self.fixed_zones
        if not use_zones:
            return ''
        if self.track:
            dt = t_frame - self.track[-1][0]
            if dt <= 0:
                return ''
            if dt > 0.25:
                self.track.clear()
                self.last_speed = self.fire_at = None
            elif abs(pointer-self.track[-1][1]) > scale*(720*dt+7):
                # 单个跳点忽略，若后续两帧形成一致的新轨迹则重新捕获。
                prev = self.rejected
                self.rejected = (t_frame, pointer)
                if not prev or not 0 < t_frame-prev[0] < 0.14 or abs(pointer-prev[1]) > scale*(720*(t_frame-prev[0])+7):
                    return ''
                self.track = [prev]
                self.last_speed = self.fire_at = self.last_snap = None
        self.rejected = None
        # 开场静止帧不应参与起速估计，保留起动前最后一帧。
        if self.last_speed is None and self.track and abs(pointer-self.track[-1][1]) < 0.75*scale:
            if len(self.track) == 1:
                self.track.clear()
        self.track.append((t_frame, pointer))
        self.track = self.track[-8:]
        speed = self._estimate_speed(scale)
        if self.last_speed is None:
            return ''
        # 两帧近距估速容易把掉帧误判成高速。低帧率仍允许两帧预约。
        if len(self.track) < 3 and self.track[-1][0]-self.track[0][0] < 0.055:
            return ''
        y_pred = pointer + speed * self.latency
        (top0, top1), (bot0, bot1) = use_zones[0], use_zones[1]
        band0, band1 = top0, bot1
        bull0, bull1 = top1, bot0
        bullseye = 0.5 * (bull0 + bull1)
        tol = min(4.0 * scale, max(2.0 * scale, 0.22 * (bull1 - bull0)))
        self.last_snap = {
            'bull0': float(bull0), 'bull1': float(bull1), 'bullseye': float(bullseye),
            'band0': float(band0), 'band1': float(band1),
            'speed': float(speed), 'pointer': float(pointer), 't_frame': float(t_frame),
        }

        # 精确预约到达红心正中心的未来开火时刻：只要已测出速度且距红心还有 >2ms，绝不提前抢按，交由 due(now) 毫秒级准点开火
        self.fire_at = None
        if len(self.track) >= 2 and self.last_speed is not None:
            eta = (bullseye - pointer) / speed - self.latency
            if 0.002 < eta <= 0.45:
                self.fire_at = t_frame + eta
                self.fire_reason = 'perfect'
                return ''

        if speed > 0:
            if bullseye - tol <= y_pred <= band1 - 2:
                self.fire_at = None
                if bull0 <= y_pred <= bull1:
                    return 'perfect'
                return 'top' if y_pred < bull0 else 'bottom'
            if self.gauge_first_t is not None and t_frame - self.gauge_first_t > 3.5 and y_pred > band1:
                self.fire_at = None
                return 'late'
        else:
            if band0 + 2 <= y_pred <= bullseye + tol:
                self.fire_at = None
                if bull0 <= y_pred <= bull1:
                    return 'perfect'
                return 'top' if y_pred < bull0 else 'bottom'
            if self.gauge_first_t is not None and t_frame - self.gauge_first_t > 3.5 and y_pred < band0:
                self.fire_at = None
                return 'late'
        return ''


def estimate_stop_y(samples, click_t, speed, height):
    """从提竿点击后的 (t_frame, pointer_y) 观测序列中识别指针真正停稳后的落点坐标 y_stop。"""
    if not samples or abs(speed) < 1e-3:
        return None
    scale = max(0.5, float(height) / 448.0)
    post = [(float(t), float(y)) for t, y in samples if t >= click_t + 0.025]
    if len(post) < 2:
        return None
    # 仅认可末段停稳。中途相邻两张重复帧后继续移动，不代表已命中。
    cluster = [post[-1][1]]
    end = post[-1][0]
    begin = end
    for t, y in reversed(post[:-1]):
        if not 0 < begin-t <= 0.16 or abs(y-cluster[0]) > 2.2*scale:
            break
        cluster.append(y)
        begin = t
    if end-begin >= 0.018 and max(cluster)-min(cluster) <= 2.8*scale:
        return float(median(cluster))
    return None
