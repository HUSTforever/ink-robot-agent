import asyncio
import base64
import io
import unittest
from unittest.mock import patch

from PIL import Image

from core.agent import Agent
from core.session import Session
from core.visual_run import VisualRun
from providers import visual
from providers.visual import Verdict
from robot_tools.player import Simulator


TRACE = [
    dict(part='上线', group=1, points=[[40, 40], [200, 40]], ms=[0, 400]),
    dict(part='下线', group=2, points=[[40, 90], [200, 90]], ms=[0, 400]),
]
MARK = [[240, 240], [340, 340]]


class TrialBackend(Simulator):
    """Minimal backend with the MuJoCo telemetry contract used by web clients."""

    def reset_motion(self):
        pass

    def telemetry(self):
        return dict(backend='mujoco', seconds=0, normal_n=0, peak_n=0,
                    contact_samples=0, joints=[0] * 6, tcp=[0, 0, 0], fault='')


def finish(agent):
    sim = agent.sim
    agent.visual = VisualRun(sim)
    for stroke in sim.strokes:
        sim.canvas.ink(stroke, 0, stroke['ms'][-1])
    sim.index = len(sim.strokes)
    sim.state = 'completed'
    agent.visual.phase = 'verified'
    agent.visual.checked = sim.index


def decode(url):
    return Image.open(io.BytesIO(base64.b64decode(url.split(',', 1)[1]))).convert('L')


class InkTrialTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(visual, 'inspect'))
        self.agent = Agent(backend_factory=TrialBackend)
        self.agent.load(TRACE, '两条线')
        self.session = Session(None, agent=self.agent)
        self.queue = self.session.subscribe()
        self.addAsyncCleanup(self.session.close)

    def complete(self):
        finish(self.agent)
        return self.agent

    async def wait_result(self):
        async with asyncio.timeout(2):
            while True:
                msg = await self.queue.get()
                if msg['type'] == 'tick' and not msg['ink_trial']['checking']:
                    return msg

    async def test_mark_is_shared_with_viewer_and_detected_by_model(self):
        agent = self.complete()
        original = agent.sim.canvas.image.copy()
        seen = []

        async def inspect(strokes, index, elapsed, frame):
            seen.append(frame.copy())
            if frame.getpixel((290, 290)) == 0:
                return Verdict(action='pause', observation='多出一条斜线')
            return Verdict(action='finish', observation='一致')

        with patch.object(visual, 'inspect', inspect):
            self.assertIsNone(self.session.ink_trial.edit(dict(
                type='ink_trial', task_id=agent.task_id, action='check')))
            msg = await self.wait_result()
            self.assertEqual(msg['ink_trial']['result'], '模型判定相符 · 一致')
            self.assertEqual(msg['ink_trial']['count'], 0)
            self.assertEqual(seen[-1].getpixel((290, 290)), 255)

            self.assertIsNone(self.session.ink_trial.edit(dict(
                type='ink_trial', task_id=agent.task_id, action='add', points=MARK)))
            msg = await self.wait_result()
            self.assertEqual(msg['ink_trial']['count'], 1)
            self.assertEqual(agent.sim.canvas.base.getpixel((290, 290)), 255)
            self.assertEqual(agent.sim.canvas.image.getpixel((290, 290)), 0)
            self.assertEqual(decode(msg['frame']).getpixel((290, 290)), 0)

            self.assertEqual(self.session.tick_event()['ink_trial']['count'], 1)
            self.assertIsNone(self.session.ink_trial.edit(dict(
                type='ink_trial', task_id=agent.task_id, action='check')))
            msg = await self.wait_result()
            self.assertEqual(msg['ink_trial']['result'], '模型建议暂停 · 多出一条斜线')
            self.assertEqual(seen[-1].getpixel((290, 290)), 0)

            self.assertIsNone(self.session.ink_trial.edit(dict(
                type='ink_trial', task_id=agent.task_id, action='clear')))
            msg = await self.wait_result()
            self.assertEqual(msg['ink_trial']['count'], 0)
            self.assertEqual(msg['ink_trial']['result'], '')
            self.assertEqual(agent.sim.canvas.image.tobytes(), original.tobytes())
            self.assertEqual(decode(msg['frame']).tobytes(), original.tobytes())

    async def test_invalid_actions_timeouts_and_state_are_rejected(self):
        agent = self.agent
        message = self.session.ink_trial.edit(dict(
            type='ink_trial', task_id=agent.task_id, action='add', points=MARK))
        self.assertIn('仿真绘制中', message)
        self.complete()
        message = self.session.ink_trial.edit(dict(
            type='ink_trial', task_id='old-task', action='add', points=MARK))
        self.assertIn('仿真绘制中', message)
        for points, error in [
                ([[361, 10]], '手绘坐标异常'),
                ([[10, -1]], '手绘坐标异常'),
                ([], '手绘笔迹长度异常'),
                ([[10, 10]] * 2049, '手绘笔迹长度异常')]:
            message = self.session.ink_trial.edit(dict(
                type='ink_trial', task_id=agent.task_id, action='add', points=points))
            self.assertIn(error, message)
        self.assertEqual(agent.sim.canvas.mark_count, 0)
        message = self.session.ink_trial.edit(dict(
            type='ink_trial', task_id=agent.task_id, action='bogus'))
        self.assertIn('未知画板操作', message)

        agent.visual.phase = 'drawing'
        message = self.session.ink_trial.edit(dict(
            type='ink_trial', task_id=agent.task_id, action='check'))
        self.assertIn('请先暂停', message)
        self.assertIsNone(self.session.ink_trial.task)

        agent.visual.phase = 'verified'
        with patch.object(visual, 'inspect', side_effect=RuntimeError('HTTP 500')):
            self.session.ink_trial.edit(dict(
                type='ink_trial', task_id=agent.task_id, action='check'))
            msg = await self.wait_result()
        self.assertIn('核对失败', msg['ink_trial']['result'])
        self.assertFalse(msg['ink_trial']['checking'])
        self.assertEqual(agent.sim.canvas.mark_count, 0)
