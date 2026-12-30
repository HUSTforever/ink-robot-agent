"""At most one group per authorization. The simulator stays parked during review."""
import asyncio
from uuid import uuid4
from io import BytesIO
from PIL import Image
from robot_tools.backend import validate_points
from robot_tools.canvas import Canvas, reference
from robot_tools.player import Simulator


class Checkpoint:
    """Keep the exact input and decision together while Dify reads multiple nodes."""
    def __init__(self, run):
        sim = run.sim
        self.strokes = run.expected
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
    def __init__(self, sim: Simulator, *, coop=False):
        self.sim = sim
        self.coop = coop
        self.waiting_hand = False
        # Only the review copy may contain hand strokes. Motion always uses the original plan.
        self.expected = list(sim.strokes)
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

    def hand_stroke(self, checkpoint_id, points):
        sim = self.sim
        if (not self.waiting_hand or not self.position_matches()
                or checkpoint_id != self.breakpoint['checkpoint_id']):
            return '回合已更新，请等轮到你再画。'
        if not isinstance(points, list) or not 2 <= len(points) <= 2048:
            return '请在画板上拖动画一笔。'
        try:
            validate_points(points)
        except ValueError:
            return '手绘坐标异常。'
        if not any(abs(x - points[0][0]) >= 1 or abs(y - points[0][1]) >= 1 for x, y in points):
            return '请拖动画一笔，轻点不会换人。'

        # The whole line is committed at pen-up. Its intermediate times are never played.
        stroke = dict(sim.strokes[sim.index], points=points, ms=list(range(len(points))))
        sim.canvas.ink(stroke, 0, stroke['ms'][-1])
        self.expected[sim.index] = stroke
        sim.index += 1
        self.waiting_hand = self.boundary = False
        self.breakpoint = None
        self.generation += 1
        self.phase = 'checking'
        self.observation = ''

    def report(self):
        status = dict(phase=self.phase,
                      checkpoint_id=self.breakpoint['checkpoint_id'] if self.breakpoint else None,
                      observation=self.observation, checked=self.checked,
                      history=self.history[-6:])
        if self.coop:
            status['waiting_hand'] = self.waiting_hand
        return status

    def command(self, action):
        sim = self.sim
        if action in ('pause', 'stop', 'cancel'):
            if self.review and not self.review.done.is_set():
                self.review.resolve('用户已中断核对，本次结果失效。')
            self.observation = ''
            self.generation += 1
            if action == 'cancel':
                self.waiting_hand = False
                self.breakpoint = None
                sim.control('cancel')
                self.phase = 'cancelled'
                return '已取消视觉绘画。'
            if self.phase != 'paused':
                self.park()
            return '已暂停，保留当前笔迹。说“继续”会重新检查画板。'
        if self.waiting_hand and action != 'swap':
            return '轮到你了，请在画板上画一笔，或说“换人”让小墨代画。'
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
            # Retrying an interrupted robot review must still hand over after approval.
            if not self.coop or self.waiting_hand:
                self.boundary = False
            self.waiting_hand = False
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
            if self.coop:
                return f'合作画完成啦！我们一起画完了 {sim.index} 笔。'
            return f'画板核对完成，共 {sim.index} 笔。' + verdict.observation
        if self.coop and self.boundary:
            self.park()
            self.waiting_hand = True
            return f'轮到你画第 {sim.index + 1} 笔（{sim.strokes[sim.index]["part"]}）。在画板上拖动，松手交给小墨。'
        if self.boundary and (self.single or (sim.teaching and
                sim.strokes[sim.index-1]['group'] != sim.strokes[sim.index]['group'])):
            self.park()
            self.single = False
            return '画板核对通过，说“继续”开始下一步。'
        self.phase = 'drawing'
        self.boundary = False
        sim.single = self.coop or self.single or verdict.action == 'draw_stroke'
        sim.control('resume')
        if self.coop:
            return f'小墨正在画第 {sim.index + 1} 笔（{sim.strokes[sim.index]["part"]}）。'
        if self.single:
            return '核对通过，画完这一笔就停。'
        stroke = sim.strokes[sim.index]
        return stroke.get('text') or f'接下来画{stroke["part"]}。'
