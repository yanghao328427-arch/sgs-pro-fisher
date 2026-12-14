import math
import random
import time
from enum import Enum

import scrcpy
from oclock import Event

from coordinate import MuMuCoordinate


class Direction(Enum):
    """简化后的方向枚举"""
    UP = (0, -1)
    DOWN = (0, 1)
    LEFT = (-1, 0)
    RIGHT = (1, 0)


class MuMuController:
    def __init__(self, controller: scrcpy.Client, settings: dict, default_offset: int = 2):
        self.default_offset = default_offset
        self._controller = controller
        self.coordinate = MuMuCoordinate(*settings['region'])
        self.timer = Event()
        self.kbs = {
            'up': settings['up'],
            'down': settings['down'],
            'left': settings['left'],
            'right': settings['right'],
            'feng': settings['wind'],
            'huo': settings['fire'],
            'lei': settings['thunder'],
            'dian': settings['electricity'],
        }

    def _get_real_pos(self, pos):
        """添加随机偏移的实际操作位置"""
        offset = self.default_offset
        return (round(pos[0] + random.randint(-offset, offset)),
                round(pos[1] + random.randint(-offset, offset)))

    def drag(self, start_pos, direction: Direction, distance=100, step_length=1, step_delay=0.0):
        """从 start_pos 沿 direction 滑动 distance 像素，方向带 ±3° 随机抖动"""
        start_pos = self.coordinate.get_coordinate(*start_pos)
        (dx, dy) = direction.value
        angle = math.radians(random.uniform(-3, 3))
        move_x = distance * (dx * math.cos(angle) - dy * math.sin(angle))
        move_y = distance * (dx * math.sin(angle) + dy * math.cos(angle))
        end_pos = (round(start_pos[0] + move_x), round(start_pos[1] + move_y))
        if step_delay > 0:
            try:
                self._controller.control.swipe(start_pos[0], start_pos[1], end_pos[0], end_pos[1], step_length, step_delay)
                return
            except TypeError:
                pass
        self._controller.control.swipe(start_pos[0], start_pos[1], end_pos[0], end_pos[1], step_length)

    def click(self, target_pos, hold_sec: float = 0.0):
        """在 target_pos 处按下并抬起（touch_id=1）；大招/斩杀按钮可传 hold_sec 避免 0ms 瞬点被游戏吞键"""
        target_pos = self.coordinate.get_coordinate(*target_pos)
        real = self._get_real_pos(target_pos)
        self._controller.control.touch(real[0], real[1], scrcpy.ACTION_DOWN, 1)
        if hold_sec > 0:
            time.sleep(hold_sec)
        self._controller.control.touch(real[0], real[1], scrcpy.ACTION_UP, 1)

    def mouse_click(self, target_pos):
        self.click(target_pos)

    def click_pixel(self, x, y, hold_sec: float = 0.02):
        """点击指定的像素坐标（不带随机偏移），用于模板匹配到的按钮"""
        self._controller.control.touch(x, y, scrcpy.ACTION_DOWN, 1)
        if hold_sec > 0:
            time.sleep(hold_sec)
        self._controller.control.touch(x, y, scrcpy.ACTION_UP, 1)

    def lambda_click(self, target_pos):
        self.click(target_pos, hold_sec=0.028)

    def kill(self, res):
        """按识别到的斩杀按钮序列依次点击（带 28ms 真实按压驻留，防 0ms 空按漏键）"""
        for r in res:
            if r in self.kbs:
                self.lambda_click(self.kbs[r])
                time.sleep(0.15)
