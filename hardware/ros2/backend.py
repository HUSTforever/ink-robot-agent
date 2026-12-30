"""ROS 2 transport backend for the PiPER MuJoCo writing simulator.

The client side intentionally talks to the robot only through ROS 2.  Today the
peer is ``inksteps_piper_sim`` (MuJoCo); replacing that node with the real
PiPER driver exposes the same deterministic ``/sim/*`` extension or the
skill-frame compatible ``/control/*`` + ``/feedback/*`` contract.

This module imports ``rclpy`` lazily, so the default simulator and direct
MuJoCo modes still run in the Python 3.12 virtualenv without ROS 2 installed.
Run the ROS 2 mode from the Python 3.10 environment created under
``/home/zdl/cx/ros2`` and source ``/home/zdl/cx/ros2/env.sh`` first.
"""
from __future__ import annotations

import atexit
import json
import os
import time
from itertools import count
from math import isfinite

from PIL import ImageDraw

from robot_tools.player import Simulator


_sequence = count(1)
_created_nodes = set()
_atexit_registered = False


def _ensure_rclpy():
    try:
        import rclpy
    except ImportError as exc:  # pragma: no cover - exercised without ROS 2
        raise RuntimeError(
            'ROS 2 Python 环境不可用：请先 `source /home/zdl/cx/ros2/env.sh`，'
            '并使用 /home/zdl/cx/ros2/venv/bin/python 启动或测试。') from exc
    if not rclpy.ok():
        rclpy.init()
    return rclpy


def _shutdown_nodes():  # pragma: no cover - process exit hook
    if not _created_nodes:
        return
    rclpy = _ensure_rclpy()
    for node in list(_created_nodes):
        try:
            node.destroy_node()
        except Exception:
            pass
    _created_nodes.clear()
    if rclpy.ok():
        try:
            rclpy.shutdown()
        except Exception:
            pass


class Ros2Piper(Simulator):
    """Drop-in ``Simulator``/``Backend`` replacement forwarding to ROS 2."""

    # Larger deterministic service batches reduce ROS 2 round trips while
    # staying well below the web playback tick.
    max_batch_ms = 32

    def __init__(self, strokes, *, timeout=10.0, service_timeout=30.0):
        super().__init__(strokes)
        global _atexit_registered
        self._timeout = float(timeout)
        self._service_timeout = float(service_timeout)
        self._closed = False
        self._last_ink = None
        self._telemetry = dict(backend='mujoco', seconds=0.0, normal_n=0.0, peak_n=0.0,
                               contact_samples=0, joints=[], tcp=[], fault='', transport='ros2')
        self.fault = ''

        rclpy = _ensure_rclpy()
        if not _atexit_registered:
            atexit.register(_shutdown_nodes)
            _atexit_registered = True

        from inksteps_piper_interfaces.srv import Advance, Control, GetSimState, ResetMotion, ResetSim

        self._rclpy = rclpy
        self._types = dict(Advance=Advance, Control=Control, GetSimState=GetSimState,
                           ResetMotion=ResetMotion, ResetSim=ResetSim)
        self._node = rclpy.create_node(f'inksteps_piper_client_{os.getpid()}_{next(_sequence)}')
        _created_nodes.add(self._node)
        self._clients = {
            'load': self._node.create_client(ResetSim, '/sim/load'),
            'control': self._node.create_client(Control, '/sim/control'),
            'advance': self._node.create_client(Advance, '/sim/advance'),
            'state': self._node.create_client(GetSimState, '/sim/state'),
            'reset_motion': self._node.create_client(ResetMotion, '/sim/reset_motion'),
        }

        request = ResetSim.Request()
        request.strokes_json = json.dumps(strokes, ensure_ascii=False, separators=(',', ':'))
        request.speed = float(self.speed)
        request.teaching = bool(self.teaching)
        try:
            response = self._call('load', request, timeout=max(self._timeout, 1.0))
        except Exception as exc:
            self.close()
            raise RuntimeError(
                '无法连接 ROS 2 仿真节点 /sim/load。请先启动：'
                '`source /home/zdl/cx/ros2/env.sh && ros2 run inksteps_piper_sim piper_sim_node`'
                f'（原因：{type(exc).__name__}: {exc}）') from exc
        if not response.ok:
            self.close()
            raise RuntimeError(f'ROS 2 仿真节点拒绝加载笔画：{response.message}')
        self._apply_state(response.state_json)
        self._set_telemetry(response.telemetry_json)

    # ------------------------------------------------------------- transport
    def _call(self, name, request, *, timeout=None):
        if self._closed:
            raise RuntimeError('ROS 2 后端已关闭')
        client = self._clients[name]
        deadline = time.monotonic() + (self._service_timeout if timeout is None else timeout)
        while not client.service_is_ready():
            if time.monotonic() >= deadline:
                raise TimeoutError(f'/sim/{name} 服务不可用')
            self._rclpy.spin_once(self._node, timeout_sec=0.01)
        future = client.call_async(request)
        while not future.done():
            if time.monotonic() >= deadline:
                try:
                    future.cancel()
                except Exception:
                    pass
                raise TimeoutError(f'/sim/{name} 调用超时')
            self._rclpy.spin_once(self._node, timeout_sec=0.005)
        return future.result()

    def _apply_state(self, state_json):
        state = json.loads(state_json)
        if 'state' in state:
            self.state = state['state']
        if 'index' in state:
            self.index = int(state['index'])
        if 'elapsed' in state:
            self.elapsed = float(state['elapsed'])
        if 'single' in state:
            self.single = bool(state['single'])
        if 'teaching' in state:
            self.teaching = bool(state['teaching'])
        if 'speed' in state:
            self.speed = float(state['speed'])
        if 'fault' in state:
            self.fault = str(state['fault'])
        return state

    def _set_telemetry(self, telemetry_json):
        data = json.loads(telemetry_json)
        data['transport'] = 'ros2'
        self._telemetry = data
        self.fault = str(data.get('fault', ''))

    # -------------------------------------------------------- Backend surface
    def reset_motion(self):
        response = self._call('reset_motion', self._types['ResetMotion'].Request())
        if not response.ok:
            raise RuntimeError(f'ROS 2 复位失败：{response.message}')
        self._apply_state(response.state_json)
        self._set_telemetry(response.telemetry_json)
        self._last_ink = None

    def control(self, action):
        if self._closed:
            return
        request = self._types['Control'].Request()
        request.action = str(action)
        request.state = str(self.state)
        request.speed = float(self.speed)
        request.index = int(self.index)
        request.elapsed = float(self.elapsed)
        request.single = bool(self.single)
        request.teaching = bool(self.teaching)
        try:
            response = self._call('control', request)
        except Exception as exc:
            self.fault = f'ROS 2 控制失败：{type(exc).__name__}: {exc}'
            if self.state == 'drawing':
                self.state = 'paused'
            return
        if not response.ok:
            self.fault = response.message or 'ROS 2 控制被拒绝'
            if action not in ('cancel', 'pause') and self.state == 'drawing':
                self.state = 'paused'
            return
        self._apply_state(response.state_json)
        self._set_telemetry(response.telemetry_json)

    def advance(self, ms):
        if self.state != 'drawing':
            return []
        if not isfinite(ms) or ms < 0:
            raise ValueError('播放时间异常')
        request = self._types['Advance'].Request()
        request.milliseconds = float(ms)
        request.state = str(self.state)
        request.speed = float(self.speed)
        request.index = int(self.index)
        request.elapsed = float(self.elapsed)
        request.single = bool(self.single)
        request.teaching = bool(self.teaching)
        try:
            response = self._call('advance', request)
        except Exception as exc:
            self.fault = f'ROS 2 推进失败：{type(exc).__name__}: {exc}'
            self.state = 'paused'
            self._telemetry['fault'] = self.fault
            return []
        if not response.ok:
            if response.message == '播放时间异常':
                raise ValueError(response.message)
            self.fault = response.message or 'ROS 2 仿真推进被拒绝'
            self.state = 'paused'
            self._telemetry['fault'] = self.fault
            return []
        self._apply_state(response.state_json)
        self._set_telemetry(response.telemetry_json)
        events = json.loads(response.events_json)
        self._apply_ink(json.loads(response.ink_pixels_json))
        if response.fault:
            self.fault = response.fault
        return events

    def _apply_ink(self, entries):
        for item in entries:
            if item is None:
                self._last_ink = None
                continue
            pixel = (int(item[0]), int(item[1]))
            if self.canvas is not None:
                draw = ImageDraw.Draw(self.canvas.base)
                x, y = pixel
                draw.ellipse((x - 1, y - 1, x + 1, y + 1), fill=0)
                if self._last_ink:
                    draw.line([self._last_ink, pixel], fill=0, width=3)
            self._last_ink = pixel

    def telemetry(self):
        return dict(self._telemetry)

    @property
    def force(self):
        return float(self._telemetry.get('normal_n', 0.0))

    @property
    def samples(self):
        return int(self._telemetry.get('contact_samples', 0))

    @property
    def peak(self):
        return float(self._telemetry.get('peak_n', 0.0))

    def close(self):
        if self._closed:
            return
        self._closed = True
        node, self._node = self._node, None
        if node is not None:
            _created_nodes.discard(node)
            try:
                node.destroy_node()
            except Exception:
                pass
