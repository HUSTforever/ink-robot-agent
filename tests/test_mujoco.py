import importlib.util
import unittest
from unittest.mock import patch

from core.agent import Agent
from providers.visual import Verdict
from settings import config


@unittest.skipUnless(importlib.util.find_spec('mujoco'), 'optional MuJoCo dependency')
class WritingTests(unittest.TestCase):
    def setUp(self):
        with patch.object(config.robot, 'backend', 'mujoco'):
            self.agent = Agent()
        strokes = [
            dict(group=1, part='横', points=[[50, 80], [90, 80], [220, 80]], ms=[0, 0, 800]),
            dict(group=2, part='竖', points=[[290, 140], [290, 260]], ms=[0, 900]),
        ]
        self.agent.load(strokes, '测试')
        self.sim = self.agent.sim
        self.agent.command('start')
        self.assertEqual(self.sim.data.time, 0)
        self.approve()

    def approve(self):
        self.agent.visual.apply(Verdict(action='draw_group', observation='一致'))

    def test_actual_contact_and_review_boundaries(self):
        s = self.sim
        list(self.agent.advance(300))
        self.assertEqual(s.canvas.image.getextrema(), (255, 255))
        list(self.agent.advance(1500))
        self.assertGreater(s.force, .02)
        self.agent.command('pause')
        paused = s.telemetry()
        self.assertEqual(list(self.agent.advance(200)), [])
        self.assertEqual(s.telemetry(), paused)
        self.agent.command('resume')
        self.approve()
        events = list(self.agent.advance(10000))
        self.assertEqual([e['type'] for e in events], ['stroke_completed', 'group_completed'])
        self.assertEqual(self.agent.visual.phase, 'checking')
        self.assertEqual(s.index, 1)
        self.assertEqual(s.force, 0)
        self.assertGreater(s.tcp.xpos[2], .022)
        self.assertEqual(s.canvas.image.getpixel((130, 80)), 0)
        self.assertEqual(s.canvas.image.getpixel((290, 200)), 255)
        self.approve()
        list(self.agent.advance(10000))
        self.assertEqual(s.index, 2)
        self.assertEqual(s.canvas.image.getpixel((290, 200)), 0)
        self.assertEqual(s.canvas.image.getpixel((255, 110)), 255)
        self.assertEqual(s.state, 'paused')
        self.agent.visual.apply(Verdict(action='finish', observation='一致'))
        self.assertEqual(s.state, 'completed')
        self.agent.command('start')
        self.assertEqual(s.samples, 0)
        self.assertEqual(s.data.time, 0)

    def test_missing_contact_blocks_completion_and_resume(self):
        with patch('hardware.mujoco.backend.CONTACT', 100):
            self.assertEqual(list(self.agent.advance(10000)), [])
        self.assertIn('落笔', self.sim.fault)
        self.assertEqual(self.sim.canvas.image.getextrema(), (255, 255))
        self.assertEqual(self.agent.visual.phase, 'paused')
        self.agent.command('resume')
        self.assertEqual(self.sim.state, 'paused')
        self.agent.command('cancel')
        self.assertEqual(self.sim.state, 'cancelled')
