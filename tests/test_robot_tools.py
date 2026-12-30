import unittest
from PIL import Image, ImageDraw

from robot_tools.backend import validate_trace
from robot_tools.interrupt import interrupt_action
from robot_tools.player import Simulator, point_at
from robot_tools.vision import observe_canvas, rectify


TRACE = [dict(group=group, part='屋顶', points=[[0, 0], [6, 8]], ms=[0, 10])
         for group in (1, 1, 2)]


class PlaybackTests(unittest.TestCase):
    def test_single_keeps_group_mode_and_survives_pause(self):
        sim = Simulator(TRACE)
        sim.control('teach')
        sim.control('stroke')
        sim.advance(5)
        sim.control('pause')
        self.assertEqual(sim.advance(50), [])
        self.assertEqual(point_at(TRACE[0], sim.elapsed), (3, 4))
        sim.control('resume')
        self.assertEqual(sim.advance(50), ['stroke_completed'])
        self.assertEqual((sim.index, sim.elapsed, sim.state), (1, 0, 'paused'))
        sim.control('resume')
        self.assertEqual(sim.advance(50), ['stroke_completed', 'group_completed'])
        self.assertEqual((sim.index, sim.state), (2, 'paused'))
        sim.control('stroke')
        self.assertEqual(sim.advance(50), ['stroke_completed', 'group_completed', 'drawing_completed'])
        self.assertEqual(sim.state, 'completed')

    def test_draw_one_while_moving(self):
        sim = Simulator(TRACE)
        sim.control('start')
        sim.advance(7)
        sim.control('stroke')
        sim.control('start')
        self.assertEqual(sim.advance(3), ['stroke_completed'])
        self.assertEqual(sim.state, 'paused')
        sim.control('finish')
        self.assertEqual(sim.advance(20)[-1], 'drawing_completed')

    def test_reject_invalid_trace(self):
        validate_trace(TRACE)
        patches = (
            dict(group=None), dict(points=[None, None]), dict(ms=[0, 0]),
            dict(ms=['0', 5]), dict(ms=[0, float('inf')]), dict(ms=[0]),
            dict(points=[[0, 0], [float('nan'), 0]]), dict(points=[[0, 0], [361, 0]]),
            dict(points=[[0, 0], [False, 0]]),
            dict(points=[[1, 1], [2, 2], [3, 3]], ms=[0, 30, 5]),
        )
        cases = [None, [], [{}], [None]]
        cases.extend([dict(TRACE[0], **patch)] for patch in patches)
        for invalid in cases:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_trace(invalid)

    def test_interrupt(self):
        for text in ('停！画错了', '小墨，别画了', '等一下', '请先暂停'):
            self.assertEqual(interrupt_action(text), 'pause')
        self.assertEqual(interrupt_action('停止绘画'), 'cancel')
        for text in ('不要停', '别暂停', '停车场'):
            self.assertIsNone(interrupt_action(text))


class VisionTests(unittest.TestCase):
    def test_guide_does_not_change_measurement_or_input(self):
        blank = Image.new('RGB', (360, 360), 'white')
        result = observe_canvas(blank, blank, [(5, 5), (5, 5), (200, 5)])
        self.assertFalse(result['kid_drew_anything'])
        self.assertEqual(result['change_ratio'], 0)
        self.assertLess(result['image'].getpixel((6, 5))[1], 255)
        self.assertEqual(result['image'].getpixel((14, 5))[1], 255)
        self.assertEqual(blank.getpixel((6, 5)), (255, 255, 255))

    def test_rectified_change(self):
        frame = Image.new('RGB', (380, 380), 'white')
        ImageDraw.Draw(frame).rectangle((10, 10, 29, 29), fill='black')
        after = rectify(frame, (1, 0, 10, 0, 1, 10, 0, 0))
        result = observe_canvas(Image.new('RGB', after.size, 'white'), after)
        self.assertTrue(result['kid_drew_anything'])
        self.assertEqual(result['change_ratio'], 400 / 360**2)
        self.assertEqual(after.getpixel((0, 0)), (0, 0, 0))
