"""ROS 2-controlled MuJoCo PiPER backend tests.

Run inside the ROS 2 Humble environment:

    source /home/zdl/cx/ros2/env.sh
    cd robot-agent
    python3 -m pytest tests/test_ros2_backend.py -q

The test starts its own ``inksteps_piper_sim`` node on an isolated
ROS_DOMAIN_ID and skips automatically outside the ROS 2 environment.
"""
import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
import unittest

from core.agent import Agent
from providers.visual import Verdict

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / 'tests') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tests'))

TRACE = [
    dict(group=1, part='横', points=[[50, 80], [90, 80], [220, 80]], ms=[0, 0, 800]),
    dict(group=2, part='竖', points=[[290, 140], [290, 260]], ms=[0, 900]),
]


def _has_ros():
    return (importlib.util.find_spec('rclpy') is not None
            and importlib.util.find_spec('inksteps_piper_interfaces') is not None)


@unittest.skipUnless(_has_ros(), 'ROS 2 Python environment is not sourced')
@unittest.skipUnless(importlib.util.find_spec('mujoco'), 'optional MuJoCo dependency')
class Ros2BackendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._old_domain = os.environ.get('ROS_DOMAIN_ID')
        os.environ['ROS_DOMAIN_ID'] = '87'
        ros2 = shutil.which('ros2')
        if not ros2:
            raise unittest.SkipTest('ros2 CLI is not on PATH')
        log = Path('/tmp/inksteps_piper_sim_test.log').open('w')
        cls._log = log
        cls.proc = subprocess.Popen(
            [ros2, 'run', 'inksteps_piper_sim', 'piper_sim_node'],
            cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        time.sleep(1.0)
        if cls.proc.poll() is not None:
            log.flush()
            detail = Path(log.name).read_text()[-2000:]
            raise RuntimeError(f'sim node exited early: {detail}')

    @classmethod
    def tearDownClass(cls):
        proc = getattr(cls, 'proc', None)
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
    def setUp(self):
        time.sleep(0.3)

    def _agent(self, factory):
        from hardware.ros2.backend import Ros2Piper  # noqa: F401 - availability check
        agent = Agent(backend_factory=factory)
        self.addCleanup(lambda: self._close(agent))
        return agent

    @staticmethod
    def _close(agent):
        sim = getattr(agent, 'sim', None)
        if sim is not None and hasattr(sim, 'close'):
            sim.close()

    def _run_direct_and_ros2(self, trace, name):
        from hardware.mujoco.backend import Piper
        from hardware.ros2.backend import Ros2Piper
        import visual_fixture

        results = {}
        for label, factory in (('direct', Piper), ('ros2', Ros2Piper)):
            agent = self._agent(factory)
            agent.load(trace, name)
            agent.command('start')
            time.sleep(0.2)
            events = visual_fixture.complete(agent)
            sim = agent.sim
            results[label] = dict(
                state=sim.state, index=sim.index, samples=sim.samples,
                png=hashlib.sha256(sim.canvas.image.tobytes()).hexdigest(),
                events=[event['type'] for event in events],
                telemetry=sim.telemetry(),
                pixels=sim.canvas.image.tobytes(),
            )
        return results

    def test_matches_direct_mujoco(self):
        results = self._run_direct_and_ros2(TRACE, 'ROS2对照')
        direct, ros2 = results['direct'], results['ros2']
        self.assertEqual(ros2['state'], 'completed')
        self.assertEqual(ros2['state'], direct['state'])
        self.assertEqual(ros2['index'], direct['index'])
        self.assertEqual(ros2['samples'], direct['samples'])
        self.assertEqual(ros2['events'], direct['events'])
        self.assertEqual(ros2['pixels'], direct['pixels'])
        self.assertEqual(ros2['png'], direct['png'])
        self.assertEqual(ros2['telemetry']['backend'], 'mujoco')
        self.assertEqual(ros2['telemetry']['transport'], 'ros2')
        without_transport = {k: v for k, v in ros2['telemetry'].items() if k != 'transport'}
        self.assertEqual(without_transport, direct['telemetry'])

    def test_pause_resume_freezes_and_matches_continuous(self):
        from hardware.ros2.backend import Ros2Piper
        from hardware.mujoco.backend import CONTACT
        import visual_fixture

        trace = [dict(group=1, part='横', points=[[50, 80], [90, 80], [220, 80]], ms=[0, 0, 1200])]
        continuous = self._run_direct_and_ros2(trace, '连续')['ros2']

        agent = self._agent(Ros2Piper)
        agent.load(trace, '暂停恢复')
        agent.command('start')
        time.sleep(0.2)
        self.assertEqual(agent.visual.phase, 'checking')
        agent.visual.apply(Verdict(action='draw_group', observation='一致'))
        list(agent.advance(350))
        list(agent.advance(1500))
        sim = agent.sim
        self.assertGreater(sim.force, CONTACT)
        self.assertEqual(agent.visual.phase, 'drawing')

        agent.command('pause')
        self.assertEqual(sim.state, 'paused')
        self.assertEqual(agent.visual.phase, 'paused')
        checkpoint = agent.visual.breakpoint
        self.assertEqual(checkpoint['robot'], sim.telemetry())
        paused = sim.telemetry()
        paused_pixels = sim.canvas.image.tobytes()
        self.assertEqual(list(agent.advance(200)), [])
        self.assertEqual(sim.telemetry(), paused)
        self.assertEqual(sim.canvas.image.tobytes(), paused_pixels)
        self.assertTrue(agent.visual.position_matches())

        agent.command('resume')
        self.assertEqual(agent.visual.phase, 'checking')
        agent.visual.apply(Verdict(action='draw_group', observation='一致'))
        events = list(agent.advance(100000))
        self.assertEqual([event['type'] for event in events], ['stroke_completed', 'group_completed'])
        self.assertEqual(sim.index, 1)
        self.assertEqual(sim.state, 'paused')
        self.assertEqual(agent.visual.phase, 'checking')
        agent.visual.apply(Verdict(action='finish', observation='一致'))
        self.assertEqual(sim.state, 'completed')
        self.assertEqual(hashlib.sha256(sim.canvas.image.tobytes()).hexdigest(), continuous['png'])
        self.assertEqual(sim.telemetry(), continuous['telemetry'])

    def test_standard_ros2_contract_demo(self):
        ros2 = shutil.which('ros2')
        env = dict(os.environ)
        env['ROS_DOMAIN_ID'] = '88'
        log = Path('/tmp/inksteps_piper_sim_contract.log').open('w')
        proc = subprocess.Popen(
            [ros2, 'run', 'inksteps_piper_sim', 'piper_sim_node'],
            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        env = dict(os.environ)
        env['ROS_DOMAIN_ID'] = '88'
        try:
            time.sleep(1.5)
            self.assertIsNone(proc.poll(), Path(log.name).read_text()[-2000:])
            result = subprocess.run(
                [sys.executable, '-m', 'inksteps_piper_sim.control_demo', '--skip-estop'],
                cwd=ROOT, env=env, capture_output=True, text=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('PASS ROS2 MuJoCo PiPER control demo', result.stdout)
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
            log.close()


if __name__ == '__main__':
    unittest.main()
