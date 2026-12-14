# -*- coding: utf-8 -*-
"""结算框与弹窗识别。

一竿结束有三种结算：上鱼（鱼卡 + 最终价格）、鱼线断了、鱼脱钩了。三者都以「再钓一次」按钮收尾，
但按钮位置略有差异，所以用模板找到按钮再点它的中心，并按标题文字判定结果。
另外识别"鱼饵数量不足"弹窗（列出可换的鱼饵，每行一个「使用」按钮）。
模板按 800x448 画面截取，其它分辨率按比例缩放。
"""
import cv2
import numpy as np

from cv_utils import cv_imread, get_path

BASE_W, BASE_H = 800, 448
TEMPLATES = {
    'again': 'again.png',            # 「再钓一次」按钮
    'price': 'result_price.png',     # 上鱼结算里的「最终价格：」
    'broke': 'result_broke.png',     # 「鱼线断了！」
    'missed': 'result_missed.png',   # 「鱼脱钩了！」
    'bait_empty': 'bait_empty.png',  # 「当前使用的鱼饵数量不足…」
    'bait_use': 'bait_use.png',      # 鱼饵弹窗里的「使用」按钮
    'cast_btn': 'cast_btn.png',      # 池塘待抛竿界面的「抛竿」按钮
}


class ResultDetector:
    AGAIN_THRESHOLD = 0.70
    TITLE_THRESHOLD = 0.65
    PRICE_THRESHOLD = 0.56
    BAIT_THRESHOLD = 0.70
    CAST_THRESHOLD = 0.72

    def __init__(self, width, height):
        self.width = width
        self.height = height
        self.templates = {}
        self.gray_templates = {}
        for key, file in TEMPLATES.items():
            img = cv_imread(get_path('assets/' + file))
            h, w = img.shape[:2]
            size = (max(1, round(w * width / BASE_W)), max(1, round(h * height / BASE_H)))
            resized = cv2.resize(img, size, interpolation=cv2.INTER_LINEAR)
            self.templates[key] = resized
            self.gray_templates[key] = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)

    def _match(self, frame, key):
        res = cv2.matchTemplate(frame, self.templates[key], cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        return score, loc

    def _match_gray(self, frame, key):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
        res = cv2.matchTemplate(gray, self.gray_templates[key], cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        return score, loc

    def detect(self, frame):
        """返回 (outcome, 按钮中心坐标)；没有结算框时返回 (None, None)。

        outcome: 'caught' 上鱼 / 'broke' 断线 / 'missed' 脱钩 / 'ended' 有结算框但认不出是哪种
        """
        if frame is None or frame.shape[0] < self.templates['again'].shape[0]:
            return None, None
        score, loc = self._match(frame, 'again')
        if score < self.AGAIN_THRESHOLD:
            return None, None
        th, tw = self.templates['again'].shape[:2]
        center = (loc[0] + tw // 2, loc[1] + th // 2)

        # 优先判定明确的失败结算（「鱼线断了！」「鱼脱钩了！」实机匹配分 0.70~1.00，上鱼页仅 0.28~0.55）
        broke = self._match(frame, 'broke')[0]
        missed = self._match(frame, 'missed')[0]
        if max(broke, missed) >= self.TITLE_THRESHOLD:
            return ('broke' if broke >= missed else 'missed'), center

        # 兼容普通/稀有/史诗/传说等不同底色鱼卡：彩色与灰度双通道匹配「最终价格：」（实机稀有鱼约 0.62~0.64，失败页仅 0.39）
        price = max(self._match(frame, 'price')[0], self._match_gray(frame, 'price')[0])
        if price >= self.PRICE_THRESHOLD:
            return 'caught', center

        # 兜底：若「再钓一次」高置信命中且位于上鱼鱼卡布局位置（x ≈ 0.71w，失败弹窗在 0.735w）且无失败标题
        if score >= 0.82 and center[0] < frame.shape[1] * 0.725 and max(broke, missed) < 0.60:
            return 'caught', center

        return 'ended', center

    def diagnose(self, frame, save=False):
        if frame is None:
            return '没有可用画面'
        fh, fw = frame.shape[:2]
        keys = ('again', 'price', 'broke', 'missed')
        if any(fh < self.templates[k].shape[0] or fw < self.templates[k].shape[1] for k in keys):
            return f'画面尺寸异常 {fw}x{fh}'
        scores = {k: self._match(frame, k)[0] for k in keys}
        scores['gray_price'] = self._match_gray(frame, 'price')[0]
        report = ' '.join(f'{k}={v:.3f}' for k, v in scores.items())
        if save:
            import os
            import tempfile
            from pathlib import Path
            from time import time_ns
            base = os.environ.get('LOCALAPPDATA') or tempfile.gettempdir()
            root = Path(base) / 'SGSFishingPro' / 'unknown'
            root.mkdir(parents=True, exist_ok=True)
            ok, data = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 94])
            if ok:
                path = root / f'cast_{time_ns()}.jpg'
                path.write_bytes(data.tobytes())
                for old in sorted(root.glob('cast_*.jpg'))[:-20]:
                    if old.stem[5:].isdigit():
                        old.unlink(missing_ok=True)
                report += f' 画面 {path}'
        return report

    def bait_empty(self, frame):
        """是否弹出了"鱼饵数量不足"窗口"""
        if frame is None:
            return False
        return self._match(frame, 'bait_empty')[0] >= self.BAIT_THRESHOLD

    def cast_ready(self, frame):
        """检测右下角是否正处于待抛竿状态（可见「抛竿」按钮）。

        命中时返回抛竿圆形按钮中心像素坐标 (cx, cy)，未命中返回 None。
        """
        if frame is None or 'cast_btn' not in self.templates:
            return None
        h, w = frame.shape[:2]
        tpl = self.templates['cast_btn']
        th, tw = tpl.shape[:2]
        x0, x1 = int(w * 0.68), int(w * 0.99)
        y0, y1 = int(h * 0.58), int(h * 0.99)
        if x1 - x0 < tw or y1 - y0 < th:
            return None
        roi = frame[y0:y1, x0:x1]
        res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        if score < self.CAST_THRESHOLD:
            return None
        cx = x0 + loc[0] + tw // 2
        # 「抛竿」文字在圆按钮偏下方，向上微移 0.06h 落到圆形按钮正中心
        cy = max(0, y0 + loc[1] + th // 2 - int(round(0.06 * h)))
        return (cx, cy)

    def bait_use_buttons(self, frame):
        """鱼饵窗口里所有「使用」按钮的中心坐标，按从上到下排列"""
        if frame is None:
            return []
        tpl = self.templates['bait_use']
        res = cv2.matchTemplate(frame, tpl, cv2.TM_CCOEFF_NORMED)
        th, tw = tpl.shape[:2]
        candidates = np.argwhere(res >= self.BAIT_THRESHOLD)
        candidates = sorted(candidates.tolist(), key=lambda p: -res[p[0], p[1]])
        buttons = []
        for y, x in candidates:
            if all(abs(x - bx) > tw // 2 or abs(y - by) > th // 2 for bx, by in buttons):
                buttons.append((x, y))
        buttons.sort(key=lambda p: p[1])
        return [(x + tw // 2, y + th // 2) for x, y in buttons]
