import functools
import struct
import time

import scrcpy
from scrcpy import const


def inject(control_type: int):
    """
    Inject control code, with this inject, we will be able to do unit test

    Args:
        control_type: event to send, TYPE_*
    """
    def wrapper(f):
        @functools.wraps(f)
        def inner(*args, **kwargs):
            b = struct.pack('>B', control_type) + f(*args, **kwargs)
            if args[0].parent.control_socket is not None:
                with args[0].parent.control_socket_lock:
                    args[0].parent.control_socket.send(b)
            return b

        return inner

    return wrapper


class ControlSender:
    def __init__(self, parent):
        self.parent = parent

    @inject(const.TYPE_INJECT_KEYCODE)
    def keycode(self, keycode: int, action: int = const.ACTION_DOWN, repeat: int = 0) -> bytes:
        """
        Send keycode to device

        Args:
            keycode: const.KEYCODE_*
            action: ACTION_DOWN | ACTION_UP
            repeat: repeat count
        """
        return struct.pack('>Biii', action, keycode, repeat, 0)

    @inject(const.TYPE_INJECT_TEXT)
    def text(self, text: str) -> bytes:
        """
        Send text to device

        Args:
            text: text to send
        """
        buffer = text.encode('utf-8')
        return struct.pack('>i', len(buffer)) + buffer

    @inject(const.TYPE_INJECT_TOUCH_EVENT)
    def touch(self, x: int, y: int, action: int = const.ACTION_DOWN, touch_id: int = 0x1234567887654321) -> bytes:
        """
        Touch screen

        Args:
            x: horizontal position
            y: vertical position
            action: ACTION_DOWN | ACTION_UP | ACTION_MOVE
            touch_id: Default using virtual id -1, you can specify it to emulate multi finger touch
        """
        x, y = max(x, 0), max(y, 0)
        return struct.pack('>BqiiHHHii', action, touch_id, int(x), int(y),
                           int(self.parent.resolution[0]), int(self.parent.resolution[1]), 65535, 1, 1)

    @inject(const.TYPE_INJECT_SCROLL_EVENT)
    def scroll(self, x: int, y: int, h: int, v: int) -> bytes:
        """
        Scroll screen

        Args:
            x: horizontal position
            y: vertical position
            h: horizontal movement
            v: vertical movement
        """
        x, y = max(x, 0), max(y, 0)
        return struct.pack('>iiHHii', int(x), int(y),
                           int(self.parent.resolution[0]), int(self.parent.resolution[1]), int(h), int(v))

    @inject(const.TYPE_BACK_OR_SCREEN_ON)
    def back_or_turn_screen_on(self, action: int = const.ACTION_DOWN) -> bytes:
        """
        If the screen is off, it is turned on only on ACTION_DOWN

        Args:
            action: ACTION_DOWN | ACTION_UP
        """
        return struct.pack('>B', action)

    @inject(const.TYPE_EXPAND_NOTIFICATION_PANEL)
    def expand_notification_panel(self) -> bytes:
        """
        Expand notification panel
        """
        return b''

    @inject(const.TYPE_EXPAND_SETTINGS_PANEL)
    def expand_settings_panel(self) -> bytes:
        """
        Expand settings panel
        """
        return b''

    @inject(const.TYPE_COLLAPSE_PANELS)
    def collapse_panels(self) -> bytes:
        """
        Collapse all panels
        """
        return b''

    def get_clipboard(self):
        """
        Get clipboard
        """
        socket = self.parent.control_socket
        with self.parent.control_socket_lock:
            socket.setblocking(False)
            while True:
                try:
                    socket.recv(1024)
                except BlockingIOError:
                    break
            socket.setblocking(True)
            b = struct.pack('>B', const.TYPE_GET_CLIPBOARD)
            socket.send(b)
            (code,) = struct.unpack('>B', socket.recv(1))
            assert code == 0
            (length,) = struct.unpack('>i', socket.recv(4))
            return socket.recv(length).decode('utf-8')

    @inject(const.TYPE_SET_CLIPBOARD)
    def set_clipboard(self, text: str, paste: bool = False) -> bytes:
        """
        Set clipboard

        Args:
            text: the string you want to set
            paste: paste now
        """
        buffer = text.encode('utf-8')
        return struct.pack('>?i', paste, len(buffer)) + buffer

    @inject(const.TYPE_SET_SCREEN_POWER_MODE)
    def set_screen_power_mode(self, mode: int = scrcpy.POWER_MODE_NORMAL) -> bytes:
        """
        Set screen power mode

        Args:
            mode: POWER_MODE_OFF | POWER_MODE_NORMAL
        """
        return struct.pack('>b', mode)

    @inject(const.TYPE_ROTATE_DEVICE)
    def rotate_device(self) -> bytes:
        """
        Rotate device
        """
        return b''

    def swipe(self, start_x: int, start_y: int, end_x: int, end_y: int, move_step_length: int = 5, step_delay: float = 0.0) -> None:
        """
        Swipe on screen

        Args:
            start_x: start horizontal position
            start_y: start vertical position
            end_x: start horizontal position
            end_y: start vertical position
            move_step_length: length per step
            step_delay: optional delay (seconds) between move events so Android registers real drag gesture
        :return:
        """
        self.touch(start_x, start_y, const.ACTION_DOWN)
        x = start_x
        y = start_y
        if end_x > self.parent.resolution[0]:
            end_x = self.parent.resolution[0]
        if end_y > self.parent.resolution[1]:
            end_y = self.parent.resolution[1]
        x_decrease = True if start_x > end_x else False
        y_decrease = True if start_y > end_y else False
        while True:
            if x_decrease:
                x -= move_step_length
                if x < end_x:
                    x = end_x
            else:
                x += move_step_length
                if x > end_x:
                    x = end_x
            if y_decrease:
                y -= move_step_length
                if y < end_y:
                    y = end_y
            else:
                y += move_step_length
                if y > end_y:
                    y = end_y
            if step_delay > 0:
                time.sleep(step_delay)
            self.touch(x, y, const.ACTION_MOVE)
            if x == end_x and y == end_y:
                if step_delay > 0:
                    time.sleep(step_delay)
                self.touch(x, y, const.ACTION_UP)
                break
