# -*- coding: utf-8 -*-
"""兼容启动入口：转发至重构后的 SGSFishing Pro 主程序 app.py。"""
import sys

from app import main

if __name__ == '__main__':
    sys.exit(main())
