"""Optional paper marks. The same composite goes to the viewer and visual controller."""
import asyncio
import logging
from PIL import Image, ImageDraw

from providers import visual
from robot_tools.backend import validate_points


class InkTrial:
    def __init__(self, session):
        self.session = session
        self.task = None
        self.result = ''

    def status(self):
        return dict(count=self.session.agent.sim.canvas.mark_count, result=self.result,
                    checking=bool(self.task))

    def edit(self, message):
        session = self.session
        agent = session.agent
        sim = agent.sim
        run = agent.visual
        if (message.get('task_id') != agent.task_id or not run or not sim.canvas or
                not hasattr(sim, 'telemetry') or run.phase not in ('paused', 'verified', 'drawing')):
            return '请在仿真绘制中、暂停或完成后操作，核对期间请稍候。'
        canvas = sim.canvas
        action = message.get('action')
        if action == 'check':
            if run.phase == 'drawing':
                return '请先暂停，再单独核对画板。'
            if self.task:
                return
            self.result = ''
            self.task = asyncio.create_task(self.check(run, run.generation, canvas))
        elif action in ('add', 'clear'):
            if action == 'add':
                points = message.get('points')
                if not isinstance(points, list) or not 1 <= len(points) <= 2048:
                    return '手绘笔迹长度异常。'
                try:
                    validate_points(points)
                except ValueError:
                    return '手绘坐标异常。'
                if canvas.marks is None:
                    canvas.marks = Image.new('L', canvas.image.size, 255)
                pen = ImageDraw.Draw(canvas.marks)
                xy = [(min(359, round(x)), min(359, round(y))) for x, y in points]
                pen.line(xy, fill=0, width=4, joint='curve')
                for x, y in (xy[0], xy[-1]):
                    pen.ellipse((x-2, y-2, x+2, y+2), fill=0)
                canvas.mark_count += 1
            else:
                canvas.marks = None
                canvas.mark_count = 0
            self.reset()
        else:
            return '未知画板操作。'
        session.publish_tick()

    def reset(self):
        if self.task:
            self.task.cancel()
        self.task = None
        self.result = ''

    async def check(self, run, generation, canvas):
        sim = run.sim
        try:
            verdict = await visual.inspect(sim.strokes, sim.index, sim.elapsed, canvas.image.copy())
            if verdict.action == 'pause':
                label = '模型建议暂停'
            elif verdict.action == ('finish' if sim.index == len(sim.strokes) else 'draw_group') or (
                    sim.index < len(sim.strokes) and verdict.action == 'draw_stroke'):
                label = '模型判定相符'
            else:
                raise ValueError('Unexpected visual action')
            result = label + ' · ' + verdict.observation
        except Exception as exc:
            logging.warning('Ink trial check failed (%s: %s)', type(exc).__name__, exc)
            result = '核对失败（模型服务异常、超时或返回格式异常），请稍后重试。'
        if self.task is not asyncio.current_task():
            return
        self.task = None
        if self.session.agent.visual is run and run.generation == generation and sim.canvas is canvas:
            self.result = result
        self.session.publish_tick()
