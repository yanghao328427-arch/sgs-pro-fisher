import os
import sys

import cv2
import numpy as np


def get_path(file):
    """资源文件路径，兼容 PyInstaller 打包后的运行目录（file 可写成 'assets/u.png'）"""
    base = getattr(sys, '_MEIPASS', os.path.abspath(os.path.dirname(__file__)))
    return str(os.path.join(base, *file.split('/')))


def cv_imread(file_path):
    """支持中文路径的图片读取"""
    return cv2.imdecode(np.fromfile(file_path, dtype=np.uint8), cv2.IMREAD_COLOR)


def phash(image, hash_size=32, dct_size=8):
    """感知哈希（pHash）"""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    resized = cv2.resize(gray, (hash_size, hash_size), interpolation=cv2.INTER_LINEAR)
    data = resized.astype(np.float32) / 255
    dct = cv2.dct(data)
    dct_low = dct[:dct_size, :dct_size]
    med = np.median(dct_low[1:, 1:])
    return (dct_low > med).flatten().astype(int).tolist()


def similar(hash1, hash2):
    """返回 (不同位数, 相似度)"""
    if len(hash1) != len(hash2):
        raise ValueError('哈希值长度不一致')
    diff = sum(a != b for a, b in zip(hash1, hash2))
    return diff, 1 - diff / len(hash1)
