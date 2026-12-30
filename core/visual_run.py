"""One group per authorization. The simulator stays parked during review."""
import asyncio
from uuid import uuid4
from io import BytesIO
from PIL import Image
from robot_tools.canvas import Canvas, reference
from robot_tools.player import Simulator


class Checkpoint:
    """Keep the exact input and decision together while Dify reads multiple nodes."""
    def __init__(self, sim):
        self.strokes = sim.strokes
        self.index = sim.index
        self.elapsed = sim.elapsed
        self.frame = sim.canvas.image.copy()
        self.done = asyncio.Event()
        self.description = '正在等待视觉模型核对。'

    def preview(self):
        pair = Image.new('L', (722, 360), 190)
        pair.paste(reference(self.strokes, self.index, self.elapsed), (0, 0))
        pair.paste(self.frame, (362, 0))
        buf = BytesIO()
        pair.save(buf, 'PNG')
        return buf.getvalue()

    def resolve(self, description):
        self.description = description
        self.done.set()


class VisualRun:
    def __init__(self, sim: Simulator):
        self.sim = sim
        self.phase = 'checking'
        self.observation = ''
        self.checked = 0
        self.generation = 0
        self.single = self.boundary = False
        self.reason = ''
        self.review = None
        self.breakpoint = None
        self.history = []
        if hasattr(sim, 'reset_motion'):
            sim.reset_motion()
        sim.canvas = Canvas()
        sim.state = 'paused'
        sim.index = sim.elapsed = 0
        sim.single = False

    def park(self):
        """Freeze the live simulator. Never reconstruct a MuJoCo stroke from elapsed."""
        sim = self.sim
        sim.control('pause')
        self.phase = 'paused'
        self.breakpoint = dict(
            checkpoint_id=uuid4().hex, index=sim.index, elapsed_ms=sim.elapsed,
            stroke_id=sim.index + 1 if sim.index < len(sim.strokes) else None,
            robot=sim.telemetry() if hasattr(sim, 'telemetry') else None,
        )

    def position_matches(self):
        point, sim = self.breakpoint, self.sim
        return (point is not None and sim.state == 'paused' and not getattr(sim, 'fault', '')
                and point['index'] == sim.index and point['elapsed_ms'] == sim.elapsed
                and point['robot'] == (sim.telemetry() if hasattr(sim, 'telemetry') else None))

    def report(self):
        return dict(phase=self.phase,
                    checkpoint_id=self.breakpoint['checkpoint_id'] if self.breakpoint else None,
                    observation=self.observation, checked=self.checked,
                    history=self.history[-6:])

    def command(self, action):
        sim = self.sim
        if action in ('pause', 'stop', 'cancel'):
            if self.review and not self.review.done.is_set():
                self.review.resolve('用户已中断核对，本次结果失效。')
            self.observation = ''
            self.generation += 1
            if action == 'cancel':
                self.breakpoint = None
                sim.control('cancel')
                self.phase = 'cancelled'
                return '已取消视觉绘画。'
            if self.phase != 'paused':
                self.park()
            return '已暂停，保留当前笔迹。说“继续”会重新检查画板。'
        if getattr(sim, 'fault', ''):
            return '仿真故障，请先取消。' + sim.fault
        if action in ('step', 'stroke', 'finish', 'auto'):
            self.single = action == 'stroke'
            if self.phase == 'drawing' and self.single:
                sim.single = True
        if self.phase == 'paused':
            if not self.position_matches():
                return '断点位置不一致，无法继续，请取消并检查仿真。'
            self.generation += 1
            self.phase = 'checking'
            self.boundary = False
            self.reason = ''
            return '正在重新核对画板，确认后从断点继续。'
        return '正在核对画板截图。' if self.phase == 'checking' else '正在按视觉判断绘画。'

    def apply(self, verdict):
        sim = self.sim
        self.observation = verdict.observation
        if verdict.action == 'pause':
            self.park()
            self.reason = verdict.observation
            return '已暂停。' + verdict.observation
        self.breakpoint = None
        self.checked = sim.index
        if verdict.action == 'finish':
            sim.state = 'completed'
            self.phase = 'verified'
            return f'画板核对完成，共 {sim.index} 笔。' + verdict.observation
        if self.boundary and (self.single or (sim.teaching and
                sim.strokes[sim.index-1]['group'] != sim.strokes[sim.index]['group'])):
            self.park()
            self.single = False
            return '画板核对通过，说“继续”开始下一步。'
        self.phase = 'drawing'
        self.boundary = False
        sim.single = self.single or verdict.action == 'draw_stroke'
        sim.control('resume')
        if self.single:
            return '核对通过，画完这一笔就停。'
        stroke = sim.strokes[sim.index]
        return stroke.get('text') or f'接下来画{stroke["part"]}。'
