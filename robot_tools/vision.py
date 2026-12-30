"""Board observation for calibrated frames, independent of camera SDKs."""
from math import ceil, dist, isfinite

from PIL import Image, ImageChops, ImageDraw

from robot_tools.backend import validate_points


def rectify(frame, coefficients):
    """Eight inverse homography coefficients, board pixel -> camera pixel."""
    if len(coefficients) != 8 or not all(isfinite(v) for v in coefficients):
        raise ValueError('画板透视参数异常')
    return frame.convert('RGB').transform(
        (360, 360), Image.Transform.PERSPECTIVE, coefficients, Image.Resampling.BILINEAR)


def _draw_guide(image, guide):
    validate_points(guide)
    # Draw into a separate layer to keep opacity uniform at overlapping samples.
    layer = Image.new('RGBA', image.size)
    draw = ImageDraw.Draw(layer)
    phase = 0
    for a, b in zip(guide, guide[1:]):
        length = dist(a, b)
        for i in range(ceil(phase), ceil(phase + length)):
            if i % 12 < 6:
                t = (i - phase) / length
                x, y = (start + (end-start)*t for start, end in zip(a, b))
                draw.ellipse((x-1, y-1, x+1, y+1), fill=(255, 0, 0, 150))
        phase += length
    if phase == 0:
        x, y = guide[0]
        draw.ellipse((x-1, y-1, x+1, y+1), fill=(255, 0, 0, 150))
    image.paste(layer, mask=layer)


def observe_canvas(before, after, guide=None, *, threshold=0.001):
    """Estimate change before drawing any guide. The input frames remain unmodified."""
    if before.size != after.size or after.size != (360, 360):
        raise ValueError('需要两张已对齐的 360×360 画板图')
    if not 0 < threshold <= 1:
        raise ValueError('画板变化阈值异常')
    diff = ImageChops.difference(before.convert('L'), after.convert('L'))
    ratio = sum(diff.histogram()[32:]) / (360 * 360)
    image = after.convert('RGB')
    if guide:
        _draw_guide(image, guide)
    return dict(image=image, change_ratio=ratio, kid_drew_anything=ratio >= threshold)
