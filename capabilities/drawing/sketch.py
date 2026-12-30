"""Unordered black outlines. Only a raster image crosses into InkSteps."""
import io
import json
import re
from pathlib import Path
from typing import Annotated

from PIL import Image, ImageDraw
from pydantic import BaseModel, ConfigDict, Field, field_validator

Coordinate = Annotated[int, Field(ge=8, le=352)]
Shape = Annotated[list[Coordinate], Field(min_length=3, max_length=48)]


class Sketch(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=24)
    shapes: list[Shape] = Field(min_length=1, max_length=32, description=(
        '360×360 白底黑线图形，顺序无关。[圆心x,圆心y,半径] 或 [x1,y1,x2,y2,...]。'
        '圆的外沿和折线都在 8 到 352 以内。'))

    @field_validator('shapes')
    @classmethod
    def check_shapes(cls, shapes):
        if len({tuple(v) for v in shapes}) != len(shapes):
            raise ValueError('画稿里有重复的线条')
        for v in shapes:
            if len(v) == 3:
                x, y, r = v
                if min(x, y) - r < 8 or max(x, y) + r > 352:
                    raise ValueError('圆超出画布')
            elif len(v) % 2 or len(set(zip(v[::2], v[1::2]))) < 2:
                raise ValueError('折线需要至少两个不同的点')
        return shapes

    def png(self):
        image = Image.new('L', (360, 360), 255)
        draw = ImageDraw.Draw(image)
        for v in self.shapes:
            if len(v) == 3:
                x, y, r = v
                draw.ellipse((x-r, y-r, x+r, y+r), outline=0, width=3)
            else:
                draw.line(v, fill=0, width=3, joint='curve')
        buf = io.BytesIO()
        image.save(buf, 'PNG')
        return buf.getvalue()


LIBRARY = json.loads(Path(__file__).with_name('sketches.json').read_text())


def offline_sketch(text):
    match = re.fullmatch(r'(?:请帮我|帮我|我想|请|我们来)?画(?:一只|一个|一朵|一条|个)?'
                         r'(小?猫咪?|小?太阳|小?房子|小屋|小?鱼|小?花)[吧。！!]*', text.strip())
    if match:
        title = {'猫': '小猫', '猫咪': '小猫', '鱼': '小鱼', '房子': '小屋',
                 '屋': '小屋', '花': '花', '太阳': '太阳'}[match[1].removeprefix('小')]
        return Sketch(title=title, shapes=LIBRARY[title])
