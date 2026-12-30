import asyncio
import unittest
from copy import deepcopy
from unittest.mock import patch

import main
from providers import visual
from providers.visual import Verdict
from test_pipeline import Socket
from visual_fixture import inspect


class CoopWebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(main, 'default_session', None))
        self.enterContext(patch.object(main.config.memory, 'enabled', False))
        self.enterContext(patch.object(main.config.robot, 'backend', 'simulator'))
        self.enterContext(patch.object(visual, 'inspect', inspect))
        self.session = main.get_session()
        self.addAsyncCleanup(self.session.close)
        self.agent = self.session.agent
        self.trace = [dict(group=1, part='横线', points=[[20, y], [180, y]], ms=[0, 10])
                      for y in (40, 80, 120, 160)]
        self.agent.load(deepcopy(self.trace), '四笔一组')
        self.ws = Socket()
        self.send = self.ws.inbox.put_nowait
        self.socket_task = asyncio.create_task(main.websocket(self.ws))
        self.addAsyncCleanup(self.disconnect)
        self.plan = await self.ws.until('plan')

    async def disconnect(self):
        self.send(None)
        await asyncio.wait_for(self.socket_task, 2)

    async def wait_hand(self, index):
        tick = await self.ws.until('tick', turn='你', index=index)
        self.assertTrue(tick['visual']['waiting_hand'])
        self.assertEqual(tick['visual']['checked'], index)
        return dict(type='coop_stroke', task_id=tick['task_id'],
                    checkpoint_id=tick['visual']['checkpoint_id'], points=[[50, 200], [140, 200]])

    async def test_alternate_within_group_and_finish_by_hand(self):
        self.send(dict(type='cmd', action='skill:coop'))
        first = await self.wait_hand(1)
        self.assertEqual(self.session.plan_event()['visual']['checkpoint_id'], first['checkpoint_id'])
        self.send(first)
        await self.ws.until('stroke_completed', actor='你', stroke_id=2)
        second = await self.wait_hand(3)
        self.assertNotEqual(first['checkpoint_id'], second['checkpoint_id'])
        sim = self.agent.sim
        self.assertEqual(sim.strokes, self.trace)
        self.assertEqual(sim.canvas.image.getpixel((100, 80)), 255)
        for y in (40, 120, 200):
            self.assertEqual(sim.canvas.image.getpixel((100, y)), 0)
        vision = self.agent.status(include_image=True)['vision']
        self.assertEqual(vision['current_image'], vision['expected_image'])
        self.assertTrue(self.session.coop_stroke(first))
        self.assertEqual(sim.index, 3)
        self.send(dict(second, points=[[30, 160], [110, 160]]))
        await self.ws.until('group_completed', actor='你', stroke_id=4)
        await self.ws.until('drawing_completed', index=4)
        finished = await self.ws.until('tick', state='completed')
        self.assertIsNone(finished['turn'])
        self.assertEqual(finished['visual']['phase'], 'verified')
        self.assertFalse(finished['visual']['waiting_hand'])
        self.send(dict(type='cmd', action='start'))
        restart = await self.wait_hand(1)
        self.assertNotEqual(restart['task_id'], first['task_id'])
        self.assertEqual(sim.canvas.image.getpixel((100, 200)), 255)
        self.assertEqual(self.agent.visual.expected, self.trace)

    async def test_invalid_duplicate_and_out_of_turn_submissions(self):
        self.send(dict(type='chat', text='一人一笔'))
        msg = await self.wait_hand(1)
        for fields in (dict(task_id='stale'), dict(checkpoint_id=None), dict(points=[[2, 2]] * 2),
                       dict(points=[[0, 1], [361, 2]]), dict(points=[[0, 0]] * 2049),
                       dict(points=[[0, 0], [True, 3]])):
            self.assertTrue(self.session.coop_stroke(dict(msg, **fields)))
        self.assertFalse(self.session.resume(task_id=msg['task_id'])['accepted'])
        for action in ('coop_next', 'step', 'stroke', 'start'):
            self.session.command(action)
        self.assertEqual(self.agent.turn(), '你')
        self.assertEqual(self.agent.sim.index, 1)
        self.assertIsNone(self.session.coop_stroke(msg))
        self.assertTrue(self.session.coop_stroke(msg))
        self.assertEqual(self.agent.sim.index, 2)
        self.session.command('cancel')
        self.assertTrue(self.session.coop_stroke(msg))
        self.assertFalse(self.agent.visual.waiting_hand)

    async def test_failed_review_retries_without_skipping_human_turn(self):
        with patch.object(visual, 'inspect', side_effect=[
                Verdict(action='draw_group', observation='开始'),
                Verdict(action='pause', observation='请重试')]):
            self.send(dict(type='chat', text='合作画'))
            await self.ws.until('answer', text='已暂停。请重试')
        self.assertFalse(self.agent.visual.waiting_hand)
        self.send(dict(type='cmd', action='resume'))
        await self.wait_hand(1)
        self.send(dict(type='cmd', action='coop_swap'))
        msg = await self.wait_hand(2)
        self.assertEqual(self.agent.sim.canvas.image.getpixel((100, 80)), 0)
        self.send(dict(type='chat', text='退出合作'))
        await self.ws.until('tick', skill=None)
        self.assertTrue(self.session.coop_stroke(msg))
        self.send(dict(type='cmd', action='resume'))
        await self.ws.until('drawing_completed', index=4)

    async def test_final_hand_stroke_waits_for_approval_and_is_not_replayed(self):
        self.send(dict(type='cmd', action='skill:coop'))
        self.send(await self.wait_hand(1))
        last = await self.wait_hand(3)
        with patch.object(visual, 'inspect', side_effect=TimeoutError):
            self.send(last)
            paused = await self.ws.until('tick', index=4, state='paused', turn=None)
            if paused['visual']['phase'] == 'checking':
                paused = await self.ws.until('tick', index=4, state='paused', turn=None)
        self.assertEqual(paused['visual']['phase'], 'paused')
        self.assertFalse(paused['visual']['waiting_hand'])
        self.assertTrue(self.session.coop_stroke(last))
        self.send(dict(type='chat', text='继续'))
        done = await self.ws.until('tick', state='completed')
        self.assertEqual(done['frame'], paused['frame'])
        self.assertEqual(done['visual']['checked'], 4)
