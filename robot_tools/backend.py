"""Nonblocking adapter contract. A device worker owns actual motion and timing."""
from typing import Protocol


class Backend(Protocol):
    strokes: list
    state: str
    index: int
    elapsed: float
    speed: float
    teaching: bool

    def control(self, action: str) -> None: ...
    def advance(self, ms: float) -> list[str]: ...


def validate_points(points):
    if not isinstance(points, (list, tuple)) or not points:
        raise ValueError('缺少画板坐标')
    for point in points:
        if (not isinstance(point, (list, tuple)) or len(point) != 2 or
                any(type(x) not in (int, float) or not 0 <= x <= 360 for x in point)):
            raise ValueError('画板坐标异常')


def validate_trace(strokes):
    """Validate logical board data. Device limits depend on physical calibration."""
    if not isinstance(strokes, (list, tuple)) or not strokes:
        raise ValueError('空轨迹')
    for stroke in strokes:
        if (not isinstance(stroke, dict) or type(stroke.get('group')) is not int or
                not isinstance(stroke.get('part'), str)):
            raise ValueError('笔画缺少分组或部件')
        points, times = stroke.get('points'), stroke.get('ms')
        validate_points(points)
        # InkSteps rounds timestamps to milliseconds, so ties are possible.
        if (not isinstance(times, (list, tuple)) or len(points) != len(times) or
                any(type(t) not in (int, float) or not 0 <= t < float('inf') for t in times) or
                times[0] != 0 or times[-1] <= 0 or any(a > b for a, b in zip(times, times[1:]))):
            raise ValueError('笔画时间戳异常')
