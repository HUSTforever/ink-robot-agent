"""One motion owner, one live checkpoint, one review per accepted resume."""
import asyncio
import unittest
from unittest.mock import patch

from core.agent import Agent
from core.session import Session
from robot_tools.player import Simulator
from visual_fixture import approve, inspect


class MotionTools(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.agent = Agent(backend_factory=Simulator)
        self.s = Session(None, agent=self.agent)
        self.addAsyncCleanup(self.s.close)
        self.agent.command('start')
        approve(self.agent)
        list(self.agent.advance(123.45))
        self.task = self.agent.task_id

    def pause(self):
        result = self.s.pause(task_id=self.task)
        self.assertTrue(result['accepted'])
        self.assertEqual(result['phase'], 'paused')
        return result['checkpoint']['checkpoint_id']

    def resume(self, point):
        return self.s.resume(task_id=self.task, checkpoint_id=point)

    async def test_repeated_pause_supersedes_queued_continue(self):
        key = self.pause()
        pending = self.s.start_chat('继续')
        self.s.command('pause')
        await asyncio.gather(pending, return_exceptions=True)
        self.assertTrue(pending.cancelled())
        self.assertEqual(self.s.status_snapshot()['visual']['checkpoint_id'], key)
        self.assertEqual(self.agent.visual.phase, 'paused')
        self.assertEqual(self.agent.sim.elapsed, 123.45)

    async def test_old_approval_does_not_restart_new_pause(self):
        started, release = asyncio.Event(), asyncio.Event()
        async def slow(*args):
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
            return await inspect(*args)
        first = self.pause()
        with patch('providers.visual.inspect', slow):
            self.assertTrue(self.resume(first)['accepted'])
            await asyncio.wait_for(started.wait(), 1)
            old_review = self.s._review_task
            self.assertFalse(self.resume(first)['accepted'])
            self.assertIs(self.s._review_task, old_review)
            second = self.pause()
            release.set()
            await asyncio.wait_for(old_review, 1)
        self.assertNotEqual(first, second)
        self.assertFalse(self.resume(first)['accepted'])
        self.assertEqual(self.agent.visual.phase, 'paused')
        with patch('providers.visual.inspect', inspect):
            self.assertTrue(self.resume(second)['accepted'])
            await self.s._review_task
        self.assertEqual(self.agent.sim.state, 'drawing')
        self.assertIsNone(self.agent.visual.breakpoint)

    async def test_fault_cancel_and_changed_position_block_resume(self):
        point = self.pause()
        self.agent.sim.elapsed += 1
        self.assertFalse(self.resume(point)['accepted'])
        self.agent.sim.elapsed -= 1
        self.agent.sim.fault = '模拟失联'
        self.assertFalse(self.resume(point)['accepted'])
        self.agent.sim.fault = ''
        self.s.command('cancel')
        self.assertFalse(self.resume(point)['accepted'])
        self.assertEqual(self.agent.sim.state, 'cancelled')

    async def test_position_rechecked_after_review(self):
        point = self.pause()
        with patch('providers.visual.inspect', inspect):
            self.assertTrue(self.resume(point)['accepted'])
            self.agent.sim.fault = '模拟失联'
            await self.s._review_task
        self.assertEqual(self.agent.visual.phase, 'paused')
        self.assertEqual(self.agent.sim.state, 'paused')

    async def test_pause_during_approach_and_lift(self):
        try:
            from hardware.mujoco.backend import Piper
        except ImportError:
            self.skipTest('optional MuJoCo dependency')
        a = Agent(backend_factory=Piper)
        a.load([dict(group=1, part='线', points=[[100, 130],[120, 130]], ms=[0, 400])], '线')
        a.command('start')
        approve(a)
        sim = a.sim
        for duration, elapsed in [(100, 0), (1600, 400)]:
            list(a.advance(duration))
            self.assertEqual(sim.elapsed, elapsed)
            motion = sim.motion
            self.assertIsNotNone(motion)
            stopped = a.pause(task_id=a.task_id)
            self.assertTrue(stopped['accepted'])
            self.assertEqual(list(a.advance(300)), [])
            self.assertEqual(stopped['checkpoint']['robot'], sim.telemetry())
            self.assertTrue(a.resume(task_id=a.task_id)['accepted'])
            approve(a)
            self.assertIs(sim.motion, motion)
        list(a.advance(2000))
        approve(a)
        self.assertEqual(sim.state, 'completed')
