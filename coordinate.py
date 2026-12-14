class MuMuCoordinate:
    """把 0~1 的相对坐标换算成模拟器分辨率下的像素坐标"""

    def __init__(self, width: int, height: int):
        self._width = width
        self._height = height

    def get_coordinate(self, rel_x, rel_y):
        return round(self._width * rel_x), round(self._height * rel_y)
