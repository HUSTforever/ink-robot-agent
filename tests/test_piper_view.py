import importlib.util
import unittest

from robot_tools.canvas import Canvas, png_url


@unittest.skipUnless(importlib.util.find_spec('mujoco'), 'optional MuJoCo dependency')
class LiveViewTest(unittest.TestCase):
    def test_view_tracks_contact_pause_and_clear(self):
        import numpy as np
        from hardware.mujoco.backend import Piper
        from hardware.mujoco.live import display_model, mj, paint, update

        m = display_model()
        d = mj.MjData(m)
        s = Piper([dict(group=1, part='横', points=[[80, 90], [245, 90]], ms=[0, 900])])
        s.canvas = Canvas()
        s.control('start')

        def sync():
            msg = dict(state=s.state, index=s.index, total=1, motion=s.telemetry())
            text = update(m, d, msg)
            paint(m, png_url(s.canvas.image))
            np.testing.assert_allclose(d.site('tcp').xpos, s.tcp.xpos, atol=1e-9)
            return text

        s.advance(250)
        sync()
        self.assertTrue((m.tex_data == 255).all())
        s.advance(1550)
        self.assertIn('DRAWING', sync())
        self.assertGreater(s.force, .02)
        self.assertLess(m.tex_data.reshape(360, 360, 3)[90, 115, 0], 255)
        s.control('pause')
        s.advance(100)
        self.assertIn('PAUSED', sync())
        self.assertAlmostEqual(d.time, 1.8)
        s.control('resume')
        s.advance(5000)
        self.assertIn('1 / 1', sync())
        self.assertEqual(s.force, 0)
        paint(m, None)
        self.assertTrue((m.tex_data == 255).all())
