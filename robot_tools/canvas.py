"""Virtual pen surface. Only executed motion deposits ink on the live image."""
import base64
from bisect import bisect_right
from io import BytesIO

from PIL import Image, ImageDraw, ImageChops

from robot_tools.player import point_at


def png_url(image):
    buf = BytesIO()
    image.save(buf, 'PNG', compress_level=1)
    return 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()


class Canvas:
    def __init__(self):
        self.base = Image.new('L', (360, 360), 255)
        self.marks = None
        self.mark_count = 0

    @property
    def image(self):
        return self.base if self.marks is None else ImageChops.darker(self.base, self.marks)

    def ink(self, stroke, start, end):
        if end <= start:
            return
        times = stroke['ms']
        points = [point_at(stroke, start)]
        points.extend(map(tuple, stroke['points'][bisect_right(times, start):bisect_right(times, end)]))
        points.append(point_at(stroke, end))
        ImageDraw.Draw(self.base).line(points, fill=0, width=3, joint='curve')


def reference(strokes, index, elapsed):
    """Render the expected prefix separately. Only the upper model judges image differences."""
    expected = Canvas()
    for stroke in strokes[:index]:
        expected.ink(stroke, 0, stroke['ms'][-1])
    if elapsed and index < len(strokes):
        expected.ink(strokes[index], 0, elapsed)

    return expected.image


def compare(strokes, index, elapsed, actual):
    return png_url(reference(strokes, index, elapsed)), png_url(actual)
