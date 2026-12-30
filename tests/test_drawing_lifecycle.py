import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from capabilities.drawing.inksteps import sample_png
from capabilities.drawing.plans import Plans
from core.session import Session
from providers import visual
from visual_fixture import inspect


class DrawingLifecycle(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.worker = AsyncMock()
        self.session = Session(Plans(self.worker))
        self.addAsyncCleanup(self.session.close)
        self.png = sample_png()

    async def test_cancel_pending_keeps_previous_plan_and_rejects_late_result(self):
        session = self.session
        previous = session.agent.task_id
        started, release = asyncio.Event(), asyncio.Event()

        async def slow(_):
            started.set()
            await release.wait()
            return dict(trace=session.agent.sim.strokes)

        self.worker.side_effect = slow
        call = asyncio.create_task(session.prepare(self.png, title='新图'))
        await asyncio.wait_for(started.wait(), 2)
        active = session.status_snapshot(include_plan=True)
        token = active['task_id']
        self.assertNotEqual(token, previous)
        self.assertEqual(active['state'], 'preparing')
        self.assertIsNone(active['plan']['current_stroke'])
        self.assertFalse(session.start(task_id=token)['accepted'])
        self.assertFalse(session.cancel(task_id=previous)['accepted'])
        self.assertTrue(session.cancel(task_id=token)['accepted'])
        self.assertEqual((await call)['error'], 'cancelled')
        release.set()
        await asyncio.gather(*session.cache.pending.values())
        self.assertEqual(session.agent.task_id, previous)
        self.assertFalse(session.start(task_id=token)['accepted'])

    async def test_invalid_trace_is_not_published_or_reused(self):
        s = self.session
        original = s.agent.sim
        self.worker.side_effect = [dict(trace=[{'part': 'bad'}]), dict(trace=original.strokes)]
        failure = await s.prepare(self.png)
        self.assertEqual(failure['error'], 'invalid_trace')
        self.assertIs(s.agent.sim, original)
        self.assertFalse(s.start(task_id=failure['task_id'])['accepted'])
        ready = await s.prepare(self.png)
        self.assertTrue(ready['accepted'])
        self.assertEqual(self.worker.await_count, 2)
        self.assertTrue(s.cancel(task_id=ready['task_id'])['accepted'])
        self.assertFalse(s.start(task_id=ready['task_id'])['accepted'])

    async def test_cancel_during_review_and_reject_active_replacement(self):
        session = self.session
        token = session.agent.task_id
        started, release = asyncio.Event(), asyncio.Event()

        async def slow(*args):
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
            return await inspect(*args)

        with patch.object(visual, 'inspect', slow):
            self.assertTrue(session.start(task_id=token)['accepted'])
            await asyncio.wait_for(started.wait(), 2)
            review = session._review_task
            self.assertEqual((await session.prepare(self.png))['error'], 'busy')
            self.assertTrue(session.cancel(task_id=token)['accepted'])
            release.set()
            await asyncio.wait_for(review, 2)
        self.assertEqual(session.agent.sim.state, 'cancelled')
        self.assertIsNotNone(session.status_snapshot(include_image=True)['vision']['current_image'])
        self.assertTrue(session.cancel(task_id=token)['accepted'])
        self.assertFalse(session.resume(task_id=token)['accepted'])
        self.worker.assert_not_awaited()
