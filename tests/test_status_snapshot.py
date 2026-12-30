import base64
import importlib.util
import json
import unittest
from datetime import datetime, timezone
from io import BytesIO
from unittest.mock import Mock, patch

from PIL import Image

from core.agent import Agent
from providers.visual import Verdict
from robot_tools.player import Simulator
from robot_tools.status import snapshot


def read_png(url):
    prefix, payload = url.split(',', 1)
    assert prefix == 'data:image/png;base64'
    return Image.open(BytesIO(base64.b64decode(payload, validate=True)), formats=['PNG'])


class StatusSnapshot(unittest.TestCase):
    def make_agent(self, factory=Simulator, target=None):
        strokes = [
            dict(group=1, part='横', points=[[50, 80], [220, 80]], ms=[0, 800]),
            dict(group=2, part='竖', points=[[290, 140], [290, 260]], ms=[0, 900]),
        ]
        with patch('core.agent.sample', return_value=strokes):
            agent = Agent(backend_factory=factory)
        agent.load(strokes, '横竖', target=target)
        return agent

    def test_default_is_lightweight(self):
        agent = self.make_agent()
        agent.sim.telemetry = Mock(side_effect=AssertionError('unexpected telemetry call'))
        with patch('robot_tools.status.reference', side_effect=AssertionError('unexpected render')):
            result = snapshot(agent)
        when = datetime.fromisoformat(result.pop('timestamp'))
        self.assertEqual(when.tzinfo, timezone.utc)
        self.assertEqual(result, agent.snapshot())

    def test_no_device_or_canvas_and_detached_plan(self):
        agent = self.make_agent()
        result = snapshot(agent, include_image=True, include_robot=True, include_plan=True)
        self.assertIsNone(result['robot'])
        self.assertIsNone(result['vision']['current_image'])
        self.assertIsNone(result['vision']['target_image'])
        self.assertEqual(read_png(result['vision']['expected_image']).getextrema(), (255, 255))
        plan = result['plan']
        self.assertEqual(plan['current_stroke'], agent.sim.strokes[0])
        self.assertEqual(plan['remaining_strokes'], agent.sim.strokes[1:])
        plan['current_stroke']['points'][0][0] = 0
        plan['remaining_strokes'][0]['ms'][1] = 0
        self.assertEqual(agent.sim.strokes[0]['points'][0][0], 50)
        self.assertEqual(agent.sim.strokes[1]['ms'][1], 900)

    def test_expected_current_target_are_distinct(self):
        target = BytesIO()
        Image.new('L', (100, 100), 200).save(target, 'PNG')
        agent = self.make_agent(target=target.getvalue())
        agent.command('start')
        agent.visual.apply(Verdict(action='draw_group', observation='测试'))
        list(agent.advance(400))
        agent.sim.canvas.marks = Image.new('L', (360, 360), 255)
        agent.sim.canvas.marks.putpixel((20, 20), 0)
        status = snapshot(agent, include_image=True)
        self.assertEqual(status['elapsed'], 400)
        vision = status['vision']
        self.assertEqual(read_png(vision['target_image']).size, (100, 100))
        actual = read_png(vision['current_image'])
        expected = read_png(vision['expected_image'])
        self.assertEqual(actual.getpixel((20, 20)), 0)
        self.assertEqual(expected.getpixel((20, 20)), 255)
        for frame in (actual, expected):
            self.assertEqual(frame.getpixel((100, 80)), 0)
            self.assertEqual(frame.getpixel((200, 80)), 255)
        list(agent.advance(500))
        agent.visual.apply(Verdict(action='draw_group', observation='测试'))
        list(agent.advance(1000))
        self.assertEqual(snapshot(agent, include_plan=True)['plan'],
                         dict(current_stroke=None, remaining_strokes=[]))

    @unittest.skipUnless(importlib.util.find_spec('mujoco'), 'optional MuJoCo dependency')
    def test_mujoco_live_read_is_consistent_and_read_only(self):
        from hardware.mujoco.backend import Piper
        agent = self.make_agent(Piper)
        agent.command('start')
        agent.visual.apply(Verdict(action='draw_group', observation='测试'))
        sim = agent.sim
        start = snapshot(agent, include_robot=True, include_image=True)
        list(agent.advance(1800))
        before = sim.telemetry()
        result = snapshot(agent, include_robot=True, include_image=True, include_plan=True)
        json.dumps(result, allow_nan=False)
        robot = result['robot']
        self.assertEqual(sim.telemetry(), before)
        self.assertEqual(robot['units']['joints'], 'rad')
        self.assertEqual(robot['units']['tcp'], 'm')
        self.assertEqual(len(robot['joints']), 6)
        self.assertEqual(robot['joints'], sim.data.qpos.tolist())
        self.assertEqual(robot['tcp'], sim.data.site('tcp').xpos.tolist())
        self.assertNotEqual(robot['joints'], start['robot']['joints'])
        frame = read_png(result['vision']['current_image'])
        self.assertNotEqual(start['vision']['current_image'], result['vision']['current_image'])
        self.assertEqual(frame.tobytes(), sim.canvas.image.tobytes())
        self.assertEqual(result['state'], 'drawing')
