"""The visual controller sees only two clean board frames and semantic progress."""
import asyncio
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from providers import dialog
from robot_tools.canvas import compare
from robot_tools.aio import timeout as aio_timeout
from settings import config


class Verdict(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['draw_group', 'draw_stroke', 'finish', 'pause']
    observation: str = Field(min_length=1, max_length=120)


async def inspect(strokes, index, elapsed, frame):
    if not dialog.available():
        raise RuntimeError('需要视觉模型')
    expected, actual = await asyncio.to_thread(
        compare, strokes, index, elapsed, frame)
    final = index == len(strokes)
    allowed = 'finish' if final else 'draw_group（画到组末再截图），需细看下一笔时可选draw_stroke（下一笔后截图）'
    stage = '全部轨迹已执行' if final else '还有下一组未执行'
    prompt = (
        '你控制虚拟绘画机械臂。图1是当前时刻应有的笔迹，图2是实时画板截图。'
        '只比较两张图的线条，不要猜测未画的部件。开画前两张空白图也属于一致。'
        '忽略抗锯齿和一两个像素的偏差。明显缺笔、多笔、错位或无法判断选pause。'
        f'当前{stage}。两图相符时选{allowed}。只返回JSON对象，'
        '{"action":"动作名","observation":"一句简短中文描述实际看到的线条"}。')
    content = [dict(type='text', text=prompt)] + [
        dict(type='image_url', image_url=dict(url=url)) for url in (expected, actual)]
    async with aio_timeout(config.model.timeout):
        msg = await dialog.complete([dict(role='user', content=content)],
                                    response_format={'type': 'json_object'}, temperature=0)
    return Verdict.model_validate_json(msg['content'])
