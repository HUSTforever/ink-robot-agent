"""Live MuJoCo window with hand perturbation for the in-process writer.

The session steps its own MjData headlessly. The window keeps a synchronized
copy for rendering; MuJoCo's passive viewer turns mouse drags into perturbation
forces on that copy, and the forces are copied back before the next step, so the
servo has to resist them like a hand pushing the real arm.
"""
import logging
import os
import threading
import time

import mujoco as mj
import numpy as np

from hardware.mujoco.backend import model
from settings import config

SIZE = 360  # board pixels, matches the ink texture
PERIOD = 1/30  # state uploads per second; rendering itself keeps running

_lock = threading.Lock()
_window = None


def enabled():
    return bool(config.robot.viewer and config.robot.backend == 'mujoco'
                and (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')))


def attach(sim):
    if not enabled():
        return
    try:
        _open().attach(sim)
    except Exception:
        logging.exception('无法打开 MuJoCo 窗口')


def detach(sim):
    window = _window
    if window is not None:
        window.detach(sim)


def _open():
    global _window
    with _lock:
        if _window is None or not _window.handle.is_running():
            _window = Window()
        return _window


class Window:
    def __init__(self):
        from mujoco import viewer
        self.model = model()
        self.data = mj.MjData(self.model)
        self.sim = None
        self.ink = None
        self.settling = False
        self.handle = viewer.launch_passive(self.model, self.data,
                                            show_left_ui=False, show_right_ui=False)
        with self.handle.lock():
            self.handle.cam.lookat[:] = (.18, 0, .16)
            self.handle.cam.distance, self.handle.cam.elevation, self.handle.cam.azimuth = .92, -39, 108
            # Preselect the pen body so Ctrl+drag works without a double click first.
            self.handle.perturb.select = self.model.body('link6').id
            self.handle.perturb.localpos[:] = (0, 0, .139)
        threading.Thread(target=self._loop, name='mujoco-window', daemon=True).start()

    def attach(self, sim):
        self.sim = sim

    def detach(self, sim):
        if self.sim is sim:
            self.sim = None
        with sim.lock:
            sim.data.xfrc_applied[:] = 0

    def _loop(self):
        try:
            while self.handle.is_running():
                sim = self.sim
                self._paint(sim)
                if sim is not None:
                    if sim.state != 'drawing':
                        # Keep the powered arm simulated while a hand is on it or
                        # while it springs back, then stop to save CPU.
                        active = bool(self.handle.perturb.active)
                        if active:
                            self.settling = True
                        if active or self.settling or sim.hold_error() > 1e-4:
                            sim.idle(round(PERIOD / self.model.opt.timestep))
                            self.settling = active or sim.hold_error() > 1e-4
                    with self.handle.lock():
                        with sim.lock:
                            self.data.qpos[:] = sim.data.qpos
                            self.data.qvel[:] = sim.data.qvel
                            self.data.ctrl[:] = sim.data.ctrl
                            self.data.time = sim.data.time
                        mj.mj_forward(self.model, self.data)
                    # sync applies the viewer's drag forces to the copy's xfrc_applied.
                    self.handle.sync(state_only=True)
                    with sim.lock:
                        sim.data.xfrc_applied[:] = self.data.xfrc_applied
                    self._status(sim)
                time.sleep(PERIOD)
        except Exception:
            logging.exception('MuJoCo 窗口已停止')
        finally:
            sim = self.sim
            if sim is not None:
                with sim.lock:
                    sim.data.xfrc_applied[:] = 0

    def _paint(self, sim):
        image = None
        if sim is not None:
            with sim.lock:
                canvas = sim.canvas
                image = canvas.image if canvas is not None else None
        raw = image.tobytes() if image is not None else b''
        if raw == self.ink:
            return
        self.ink = raw
        texture = self.model.tex_data.reshape(SIZE, SIZE, 3)
        texture[:] = 255
        if raw:
            ink = np.frombuffer(raw, np.uint8).reshape(SIZE, SIZE) < 128
            texture[ink] = (17, 52, 129)
        self.handle.update_texture(self.model.texture('ink').id)

    def _status(self, sim):
        text = (f"PiPER   /   {sim.state.upper()}\n"
                f"Strokes    {sim.index} / {len(sim.strokes)}\n"
                f"Time       {sim.data.time:.2f} s\n"
                f"Force      {sim.force:.2f} N\n"
                f"已选笔尖：Ctrl+右键拖动施加外力")
        self.handle.set_texts((mj.mjtFont.mjFONT_NORMAL, None, text, ''))
