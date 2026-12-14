# -*- coding: utf-8 -*-
"""生成程序图标 assets/app.ico（圆角方块 + 渐变 + 鱼形），供 PyInstaller 和窗口使用。

用法: .venv\\Scripts\\python.exe tools\\make_icon.py
"""
import os

import numpy as np
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'assets', 'app.ico')
TEAL, SKY = (45, 212, 191), (56, 189, 248)


def make(size):
    k = 8                                   # 超采样后缩小，得到平滑边缘
    s = size * k
    img = Image.new('RGBA', (s, s), (0, 0, 0, 0))
    # 对角渐变
    yy, xx = np.mgrid[0:s, 0:s]
    t = ((xx + yy) / (2 * s)).astype(np.float32)
    grad = np.stack([np.array(TEAL[i]) * (1 - t) + np.array(SKY[i]) * t for i in range(3)], axis=-1).astype(np.uint8)
    bg = Image.fromarray(grad, 'RGB').convert('RGBA')
    mask = Image.new('L', (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, s - 1, s - 1), radius=int(s * 0.24), fill=255)
    img.paste(bg, (0, 0), mask)
    d = ImageDraw.Draw(img)
    # 鱼身、鱼尾、鱼眼（归一化坐标）
    body = [(0.16, 0.50), (0.22, 0.36), (0.36, 0.27), (0.52, 0.25), (0.68, 0.30), (0.80, 0.40),
            (0.84, 0.50), (0.80, 0.60), (0.68, 0.70), (0.52, 0.75), (0.36, 0.73), (0.22, 0.64)]
    d.polygon([(x * s, y * s) for x, y in body], fill=(255, 255, 255, 255))
    d.polygon([(0.19 * s, 0.50 * s), (0.07 * s, 0.33 * s), (0.10 * s, 0.50 * s), (0.07 * s, 0.67 * s)],
              fill=(255, 255, 255, 255))
    r = 0.045 * s
    cx, cy = 0.70 * s, 0.44 * s
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(8, 30, 40, 255))
    d.line([(0.34 * s, 0.46 * s), (0.46 * s, 0.43 * s), (0.58 * s, 0.46 * s)], fill=(200, 235, 240, 255),
           width=max(1, int(0.02 * s)))
    return img.resize((size, size), Image.LANCZOS)


def main():
    sizes = [16, 24, 32, 48, 64, 128, 256]
    frames = [make(n) for n in sizes]
    frames[-1].save(OUT, format='ICO', sizes=[(n, n) for n in sizes], append_image=frames[:-1])
    print('icon written:', OUT)


if __name__ == '__main__':
    main()
