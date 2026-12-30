"""PNG-to-plan, start and cancellation through the three client adapters."""
import asyncio
import base64
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

import main
from capabilities.drawing.inksteps import sample_png
from capabilities.drawing.plans import Plans
from core.session import Session
from test_pipeline import Socket
from visual_fixture import inspect

TRACE = [dict(part='线', group=1, points=[[50, 50], [100, 100]], ms=[0, 5000])]
PNG = {'content-type': 'image/png'}


class LifecycleAPI(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(main.config.robot, 'backend', 'simulator'))
        self.enterContext(patch.object(main.config.memory, 'enabled', False))
        self.enterContext(patch('providers.visual.inspect', inspect))
        self.infer = AsyncMock(return_value={'trace': TRACE})
        self.session = Session(Plans(self.infer))
        self.enterContext(patch.object(main, 'default_session', self.session))
        self.addAsyncCleanup(self.session.close)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                        base_url='http://localhost')
        self.addAsyncCleanup(self.client.aclose)
        self.png = sample_png()
        self.image = 'data:image/png;base64,' + base64.b64encode(self.png).decode('ascii')

    async def test_http_start_cancel_and_reprepare(self):
        initial = self.session.agent.task_id
        prepared = await self.client.post('/api/prepare?title=测试', content=self.png, headers=PNG)
        self.assertEqual(prepared.status_code, 200, prepared.text)
        self.assertEqual(prepared.headers['Cache-Control'], 'no-store')
        self.assertEqual(prepared.json()['state'], 'ready')
        data = {'task_id': prepared.json()['task_id']}
        self.assertNotEqual(initial, data['task_id'])
        self.assertEqual(self.session.agent.name, '测试')
        stale = await self.client.post('/api/start', json={'task_id': initial})
        self.assertEqual(stale.status_code, 409)
        start = await self.client.post('/api/start', json=data)
        self.assertEqual(start.json()['phase'], 'checking')
        self.assertEqual((await self.client.post('/api/start', json=data)).status_code, 409)
        cancelled = await self.client.post('/api/cancel', json=data)
        self.assertTrue(cancelled.json()['accepted'])
        self.assertEqual(cancelled.json()['state'], 'cancelled')
        self.assertEqual((await self.client.post('/api/resume', json=data)).status_code, 409)
        again = await self.client.post('/api/prepare', content=self.png, headers=PNG)
        self.assertTrue(again.json()['accepted'])
        self.assertNotEqual(again.json()['task_id'], data['task_id'])
        self.assertEqual((await self.client.post('/api/cancel', json=data)).status_code, 409)

    async def test_validation(self):
        for path in ('start', 'cancel'):
            for bad in ({}, {'task_id': 3}, {'task_id': 'ok', 'extra': True}):
                self.assertEqual((await self.client.post('/api/'+path, json=bad)).status_code, 422)
        for headers, body, code in [
                ({}, self.png, 415),
                ({**PNG, 'origin': 'http://other.invalid'}, self.png, 403),
                (PNG, b'x' * (10 * 1024**2 + 1), 413),
                (PNG, b'not a png', 422)]:
            response = await self.client.post('/api/prepare', content=body, headers=headers)
            self.assertEqual(response.status_code, code, response.text)
        self.infer.assert_not_awaited()

    async def connect(self):
        socket = Socket()
        task = asyncio.create_task(main.websocket(socket))
        async def close():
            await socket.inbox.put(None)
            await asyncio.wait_for(task, 2)
        self.addAsyncCleanup(close)
        await socket.until('plan')
        return socket

    async def test_websocket_success_and_invalid_image(self):
        ws = await self.connect()
        for bad in ['invalid', 'data:image/png;base64,???']:
            await ws.inbox.put(dict(type='prepare', image=bad))
            self.assertFalse((await ws.until('control_result', action='prepare'))['accepted'])
        await ws.inbox.put(dict(type='prepare', image=self.image))
        prepared = await ws.until('control_result', action='prepare')
        self.assertTrue(prepared['accepted'])
        for action in ('start', 'cancel'):
            await ws.inbox.put(dict(type='cmd', action=action, task_id=prepared['task_id']))
            self.assertTrue((await ws.until('control_result', action=action))['accepted'])

    async def test_websocket_can_cancel_while_inference_pending(self):
        started, release = asyncio.Event(), asyncio.Event()
        async def infer(_):
            started.set()
            await release.wait()
            return dict(trace=TRACE)
        self.infer.side_effect = infer
        ws = await self.connect()
        await ws.inbox.put(dict(type='prepare', image=self.image))
        try:
            await asyncio.wait_for(started.wait(), 2)
            await ws.inbox.put(dict(type='status'))
            status = await ws.until('status')
            await ws.inbox.put(dict(type='cmd', action='cancel', task_id=status['task_id']))
            replies = {result['action']: result for result in
                       [await ws.until('control_result'), await ws.until('control_result')]}
            self.assertTrue(replies['cancel']['accepted'])
            self.assertFalse(replies['prepare']['accepted'])
        finally:
            release.set()
        await asyncio.sleep(0)
        self.assertNotEqual(self.session.agent.sim.strokes, TRACE)

    async def test_dify_direct_planner_separate_from_chat_prepare(self):
        path = f'/api/dify/{uuid4()}/{uuid4()}/'
        self.assertEqual((await self.client.post(path+'intent', content='开始画')).text, 'control')
        with patch.object(main.cache, 'get', AsyncMock(return_value=('k', 'hit'))), \
                patch.dict(main.cache.traces, k=TRACE):
            prepared = await self.client.post(path+'drawing/prepare', content=self.png, headers=PNG)
        self.assertEqual(prepared.status_code, 200, prepared.text)
        self.assertEqual((await self.client.post(path+'control')).status_code, 409)
        data = {'task_id': prepared.json()['task_id']}
        self.assertNotEqual(data['task_id'], self.session.agent.task_id)
        for action in ('start', 'cancel'):
            response = await self.client.post(path+action, json=data)
            self.assertTrue(response.json()['accepted'])
        self.assertEqual(self.session.agent.sim.state, 'ready')
