"""PiPER dynamics. Each session owns its data, while the compiled model is shared."""
import threading
from functools import lru_cache
from math import ceil, isfinite
from pathlib import Path
from xml.etree import ElementTree as ET

import mujoco as mj
import numpy as np
from PIL import ImageDraw

from robot_tools.player import Simulator
from settings import config

SCALE = .00032  # metres per board pixel
CONTACT = .02  # newtons


@lru_cache(maxsize=1)
def model():
    """Compile the scene with an ink surface that never takes part in contacts."""
    path = Path(__file__).with_name('scene.xml')
    root = ET.parse(path).getroot()
    compiler = root.find('compiler')
    compiler.set('meshdir', str((path.parent/compiler.get('meshdir')).resolve()))
    asset = root.find('asset')
    ET.SubElement(asset, 'texture', name='ink', type='2d', builtin='flat',
                  width='360', height='360', rgb1='1 1 1')
    ET.SubElement(asset, 'material', name='ink', texture='ink', rgba='.99 .99 .97 1')
    paper = root.find(".//geom[@name='paper']")
    x, y, z = map(float, paper.get('pos').split())
    top = z + float(paper.get('size').split()[2])
    half = SCALE*180
    ET.SubElement(root.find('worldbody'), 'geom', name='drawing', type='box',
                  pos=f'{x} {y} {top+.000025}', size=f'{half} {half} .000025',
                  material='ink', contype='0', conaffinity='0')
    m = mj.MjModel.from_xml_string(ET.tostring(root, encoding='unicode'))
    m.vis.headlight.ambient[:] = .48
    m.vis.headlight.diffuse[:] = .48
    return m


def solve(model, ref, xyz):
    # Joint 6 is coaxial with the pen. Leave roll fixed.
    jac = np.zeros((3, 6))
    rot = np.zeros_like(jac)
    tcp = model.site('tcp').id
    for _ in range(20):
        mj.mj_forward(model, ref)
        axis = ref.site_xmat[tcp].reshape(3, 3)[:, 2]
        delta = np.r_[xyz - ref.site_xpos[tcp], np.cross(axis, [0, 0, -1])[:2]]
        if np.linalg.norm(delta) < 1e-8 and axis[2] < 0:
            if np.any((ref.qpos < model.jnt_range[:, 0]) | (ref.qpos > model.jnt_range[:, 1])):
                raise ValueError(f'Joint limit at {xyz}')
            return ref.qpos.copy()
        mj.mj_jacSite(model, ref, jac, rot, tcp)
        ref.qpos[:5] += np.linalg.solve(np.vstack((jac, rot[:2]))[:, :5], delta)
    raise ValueError(f'IK failed at {xyz}')


class Piper(Simulator):
    max_batch_ms = 16  # Simulation time between opportunities to process controls.

    def __init__(self, strokes):
        super().__init__(strokes)
        self.m = model()
        self.data, self.ref = mj.MjData(self.m), mj.MjData(self.m)
        self.lock = threading.Lock()  # Shared with the desktop window's sync thread.
        self.hold = None  # Joint pose the powered arm holds between tasks.
        # Optional transport hook: the ROS 2 bridge mirrors ink pixels generated
        # in this process without sharing a PIL canvas across processes.
        self.ink_log = None
        paper = self.m.geom('paper')
        self.center = paper.pos + [0, 0, paper.size[2]]
        self.pair = {paper.id, self.m.geom('nib').id}
        self.tcp = self.data.site('tcp')
        self.wrench = np.zeros(6)
        self.reset_motion()
        if config.robot.viewer and config.robot.backend == 'mujoco':
            from hardware.mujoco import gui
            gui.attach(self)

    def reset_motion(self):
        with self.lock:
            for data in self.data, self.ref:
                mj.mj_resetDataKeyframe(self.m, data, 0)
                mj.mj_forward(self.m, data)
            self.motion = None
            self.last = None
            self.credit = self.force = self.peak = self.samples = 0
            self.fault = ''
            self.hold = None

    def control(self, action):
        super().control(action)
        if action == 'cancel' and self.state == 'cancelled':
            # Discard queued simulation work, preserving the last observed pose and ink.
            if self.motion is not None:
                self.motion.close()
            self.motion = None
            self.credit = 0

    def telemetry(self):
        return dict(backend='mujoco', seconds=round(self.data.time, 3),
                    normal_n=round(self.force, 4), peak_n=round(self.peak, 4),
                    contact_samples=self.samples, joints=self.data.qpos.tolist(),
                    tcp=self.tcp.xpos.tolist(), fault=self.fault)

    def targets(self, stroke):
        points = np.asarray(stroke['points'], dtype=float)
        xy = (points - 180) * [SCALE, -SCALE] + self.center[:2]
        surface = self.center[2]
        high, low = surface + .015, surface - .00025
        pos = self.ref.site('tcp').xpos.copy()

        def segment(goal, duration, start=0, end=0, smooth=True):
            nonlocal pos
            n = max(1, ceil(duration))
            diff = goal - pos
            for i in range(1, n+1):
                t = i/n
                if smooth:
                    t = t**3 * (10 - 15*t + 6*t*t)
                yield pos + t*diff, start + t*(end-start)
            pos = goal

        yield from segment(np.r_[xy[0], high], max(500, np.linalg.norm(pos[:2]-xy[0])*10000))
        yield from segment(np.r_[xy[0], low], 550)
        yield from segment(pos, 80)
        times = stroke['ms']
        for i in range(1, len(points)):
            length = np.linalg.norm(xy[i]-xy[i-1])
            duration = max(length/.000035, times[i]-times[i-1])
            yield from segment(np.r_[xy[i], low], duration, times[i-1], times[i], False)
        yield from segment(pos, 100, times[-1], times[-1])
        yield from segment(np.r_[xy[-1], high], 550, times[-1], times[-1])

    def joint_control(self, q, prev):
        m, d = self.m, self.data
        d.ctrl[:] = q - m.actuator_biasprm[:, 2]/m.actuator_gainprm[:, 0]*(q-prev)/m.opt.timestep

    def step(self, xyz):
        m, d = self.m, self.data
        with self.lock:
            prev = self.ref.qpos.copy()
            self.joint_control(solve(m, self.ref, xyz), prev)
            mj.mj_step(m, d)
            mj.mj_forward(m, d)
            if (d.warning.number.any() or not np.isfinite(d.qpos).all() or
                    np.any((d.qpos < m.jnt_range[:, 0]) | (d.qpos > m.jnt_range[:, 1]))):
                raise RuntimeError('关节越界或仿真异常')
            self.force = 0.
            for i, contact in enumerate(d.contact):
                if set(contact.geom) != self.pair:
                    raise RuntimeError('发生笔尖与纸张以外的碰撞')
                mj.mj_contactForce(m, d, i, self.wrench)
                self.force += self.wrench[0]
            if self.force <= CONTACT:
                if self.ink_log is not None and self.last is not None:
                    self.ink_log.append(None)
                self.last = None
                return
            self.samples += 1
            self.peak = max(self.peak, self.force)
            pixel = tuple(np.rint((self.tcp.xpos[:2]-self.center[:2])/[SCALE, -SCALE]+180).astype(int))
            if self.last != pixel:
                if self.canvas is not None:
                    draw = ImageDraw.Draw(self.canvas.base)
                    x, y = pixel
                    draw.ellipse((x-1, y-1, x+1, y+1), fill=0)
                    if self.last:
                        draw.line([self.last, pixel], fill=0, width=3)
                if self.ink_log is not None:
                    self.ink_log.append([int(pixel[0]), int(pixel[1])])
            self.last = pixel

    def idle(self, steps):
        """Power-hold between tasks so the open window stays pushable."""
        if self.state not in ('ready', 'completed', 'cancelled'):
            return False
        with self.lock:
            if self.hold is None:
                self.hold = self.data.qpos.copy()
            self.data.ctrl[:] = self.hold
            for _ in range(steps):
                mj.mj_step(self.m, self.data)
            mj.mj_forward(self.m, self.data)
        return True

    def hold_error(self):
        """Largest joint deviation from the powered hold pose."""
        if self.hold is None:
            return 0.
        with self.lock:
            return float(np.abs(self.data.qpos - self.hold).max())

    def close(self):
        from hardware.mujoco import gui
        gui.detach(self)

    def advance(self, ms):
        if self.state != 'drawing':
            return []
        self.hold = None
        if not isfinite(ms) or ms < 0:
            raise ValueError('播放时间异常')
        self.credit += ms * self.speed
        events = []
        try:
            while self.credit >= 1:
                if self.motion is None:
                    self.motion = self.targets(self.strokes[self.index])
                    self.before = self.samples
                target = next(self.motion, None)
                if target is not None:
                    xyz, self.elapsed = target
                    self.step(xyz)
                    self.credit -= 1
                    continue
                if self.samples == self.before or self.force or self.tcp.xpos[2] < self.center[2]+.002:
                    raise RuntimeError('未检测到落笔或抬笔失败')
                self.motion = None
                self.elapsed = 0
                self.index += 1
                events.append('stroke_completed')
                done = self.index == len(self.strokes)
                end = done or self.strokes[self.index]['group'] != self.strokes[self.index-1]['group']
                if end:
                    events.append('group_completed')
                if self.single or done or (end and (self.teaching or self.canvas is not None)):
                    self.single = False
                    self.credit = 0
                    self.state = 'completed' if done and self.canvas is None else 'paused'
                    if self.state == 'completed':
                        events.append('drawing_completed')
                    break
        except (ValueError, RuntimeError, np.linalg.LinAlgError, mj.FatalError) as exc:
            self.fault = str(exc)
            self.state = 'paused'
        return events
