"""Task-bound HTTP and WebSocket controls, with no hardware or remote model."""
import asyncio
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx

import main
from core.agent import Agent
from core.session import Session
from robot_tools.player import Simulator
from test_pipeline import Socket
from visual_fixture import approve, inspect


class PauseAPI(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch('providers.visual.inspect', inspect))
        self.enterContext(patch.object(main.config.robot, 'backend', 'simulator'))
        self.enterContext(patch.object(main.config.memory, 'enabled', False))
        self.agent = Agent(backend_factory=Simulator)
        self.session = Session(None, agent=self.agent)
        self.enterContext(patch.object(main, 'default_session', self.session))
        self.addAsyncCleanup(self.session.close)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                        base_url='http://localhost')
        self.addAsyncCleanup(self.client.aclose)
        self.agent.command('start')
        approve(self.agent)
        list(self.agent.advance(40))
        self.data = dict(task_id=self.agent.task_id)

    async def test_http_pause_and_resume(self):
        paused = await self.client.post('/api/pause', json=self.data,
                                        headers={'Origin': 'http://localhost'})
        self.assertEqual(paused.status_code, 200)
        point = paused.json()['checkpoint']
        self.assertEqual(point['elapsed_ms'], 40)
        self.assertEqual(paused.json()['phase'], 'paused')
        stale = await self.client.post('/api/resume', json=dict(self.data, checkpoint_id='old'))
        self.assertEqual(stale.status_code, 409)
        self.assertFalse(stale.json()['accepted'])
        self.assertEqual(self.agent.sim.state, 'paused')
        data = dict(self.data, checkpoint_id=point['checkpoint_id'])
        resumed = await self.client.post('/api/resume', json=data)
        self.assertTrue(resumed.json()['accepted'])
        self.assertEqual(resumed.json()['phase'], 'checking')
        await asyncio.sleep(0)
        self.assertEqual(self.agent.sim.state, 'drawing')
        self.assertEqual((await self.client.post('/api/resume', json=data)).status_code, 409)

    async def test_rejected_controls_do_not_interrupt(self):
        rev = self.agent.rev
        for invalid in ({}, {'task_id': 1}, {'task_id': ''}, dict(self.data, force=True)):
            self.assertEqual((await self.client.post('/api/pause', json=invalid)).status_code, 422)
        denied = await self.client.post('/api/pause', json=self.data,
                                        headers={'Origin': 'http://other.invalid'})
        self.assertEqual(denied.status_code, 403)
        stale = await self.client.post('/api/pause', json={'task_id': 'stale'})
        self.assertEqual(stale.status_code, 409)
        self.assertFalse(stale.json()['accepted'])
        self.assertEqual(self.agent.rev, rev)
        self.assertEqual(self.agent.sim.state, 'drawing')

    async def test_websocket_results_scoped_to_requester(self):
        peer = self.session.subscribe()
        ws = Socket()
        task = asyncio.create_task(main.websocket(ws))
        try:
            await ws.until('plan')
            rev = self.agent.rev
            await ws.inbox.put(dict(type='cmd', action='pause', task_id='stale'))
            self.assertFalse((await ws.until('control_result'))['accepted'])
            self.assertEqual(self.agent.rev, rev)
            await ws.inbox.put(dict(type='cmd', action='pause', **self.data))
            paused = await ws.until('control_result', action='pause')
            self.assertTrue(paused['accepted'])
            await ws.inbox.put(dict(type='cmd', action='resume', **self.data,
                                    checkpoint_id=paused['checkpoint']['checkpoint_id']))
            self.assertTrue((await ws.until('control_result', action='resume'))['accepted'])
            while not peer.empty():
                self.assertNotEqual(peer.get_nowait()['type'], 'control_result')
            await ws.until('tick', state='drawing')
            # Legacy clients still use command messages without a task ID.
            await ws.inbox.put(dict(type='cmd', action='pause'))
            self.assertIn('暂停', (await ws.until('answer'))['text'])
        finally:
            await ws.inbox.put(None)
            await task

    async def test_direct_dify_pause_invalidates_pending_resume_only_on_acceptance(self):
        room = uuid4()
        path = f'/api/dify/{room}/{uuid4()}/'
        self.assertEqual((await self.client.post(path+'intent', content='开始画')).text, 'control')
        (await self.client.post(path+'control')).raise_for_status()
        previous = path
        path = f'/api/dify/{room}/{uuid4()}/'
        self.assertEqual((await self.client.post(path+'intent', content='继续')).text, 'control')
        data = dict(task_id=(await self.client.get(path+'status')).json()['task_id'])
        self.assertEqual((await self.client.post(previous+'pause', json=data)).status_code, 409)
        self.assertEqual((await self.client.post(path+'pause', json=self.data)).status_code, 409)
        self.assertIn('resume', (await self.client.post(path+'call')).text)
        paused = await self.client.post(path+'pause', json=data)
        self.assertTrue(paused.json()['accepted'])
        self.assertEqual((await self.client.post(path+'control')).status_code, 409)
        self.assertEqual((await self.client.get(path+'status')).json()['state'], 'paused')
        self.assertTrue((await self.client.post(path+'resume', json=data)).json()['accepted'])
        self.assertEqual(self.agent.sim.state, 'drawing')

    async def test_late_dify_intent_cannot_undo_direct_pause(self):
        room = uuid4()
        path = f'/api/dify/{room}/{uuid4()}/'
        await self.client.post(path+'intent', content='开始画')
        (await self.client.post(path+'control')).raise_for_status()
        data = dict(task_id=(await self.client.get(path+'status')).json()['task_id'])
        path = f'/api/dify/{room}/{uuid4()}/'
        started, release = asyncio.Event(), asyncio.Event()

        async def slow_chat(*args, **kwargs):
            started.set()
            await release.wait()
            return 'resume', ''

        with patch('providers.dialog.chat', slow_chat):
            pending = asyncio.create_task(self.client.post(path+'intent', content='请为我讲解一下'))
            try:
                await asyncio.wait_for(started.wait(), 1)
                self.assertTrue((await self.client.post(path+'pause', json=data)).json()['accepted'])
            finally:
                release.set()
                await pending
        self.assertEqual((await self.client.post(path+'control')).status_code, 409)
        self.assertEqual((await self.client.get(path+'status')).json()['state'], 'paused')
