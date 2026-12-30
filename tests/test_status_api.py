import asyncio
import importlib.util
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx

import main
from core.agent import Agent
from core.session import Session
from providers import dialog
from robot_tools.player import Simulator
from test_pipeline import Socket
from visual_fixture import approve


def call(name, **options):
    return {'tool_calls': [{'function': {'name': name, 'arguments': json.dumps(options)}}]}


class StatusAPI(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.agent = Agent(backend_factory=Simulator)
        self.session = Session(None, agent=self.agent)
        self.enterContext(patch.object(main, 'default_session', self.session))
        self.addAsyncCleanup(self.session.close)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                        base_url='http://localhost')
        self.addAsyncCleanup(self.client.aclose)

    async def test_options_and_aliases(self):
        schema = dialog.intent_payload('快照', {}, [])['tools'][1]['function']
        self.assertEqual(set(schema['parameters']['properties']),
                         {'include_robot', 'include_plan', 'include_image'})
        for name in ('state', 'status'):
            self.assertEqual(dialog.decode(call(name)), (name, ''))
            for opts in ({'include_robot': 'false'}, {'include_image': 1}, {'other': True}):
                with self.assertRaises(ValueError):
                    dialog.decode(call(name, **opts))
        self.assertNotIn('vision', (await self.client.get('/api/status')).json())
        response = await self.client.get('/api/status?include_robot=true&include_plan=true')
        self.assertEqual(response.headers['cache-control'], 'no-store')
        self.assertIsNone(response.json()['robot'])
        self.assertEqual(len(response.json()['plan']['remaining_strokes']), 19)
        self.assertEqual((await self.client.get('/api/status?include_image=bad')).status_code, 422)

    async def test_websocket_only_requester_and_no_motion(self):
        ws = Socket()
        peer = self.session.subscribe()
        task = asyncio.create_task(main.websocket(ws))
        try:
            await ws.until('plan')
            before = self.agent.rev
            await ws.inbox.put(dict(type='status', include_robot=1))
            await ws.until('error')
            await ws.inbox.put(dict(type='status', include_image=True))
            data = await ws.until('status')
            self.assertIsNone(data['vision']['current_image'])
            self.assertTrue(peer.empty())
            self.assertEqual(self.agent.rev, before)
        finally:
            await ws.inbox.put(None)
            await task

    @unittest.skipUnless(importlib.util.find_spec('mujoco'), 'optional MuJoCo dependency')
    async def test_mujoco_http_and_tool(self):
        from hardware.mujoco.backend import Piper
        agent = self.session.agent = Agent(backend_factory=Piper)
        agent.command('start')
        approve(agent)
        list(agent.advance(2400))
        sim = agent.sim
        self.assertGreater(sim.samples, 0)
        response = await self.client.get('/api/status?include_image=true&include_robot=true')
        data = response.json()
        self.assertEqual(data['robot']['joints'], sim.data.qpos.tolist())
        self.assertEqual(data['vision']['current_image'], self.session.tick_event()['frame'])
        agent.command('pause')
        q = self.session.subscribe()
        with patch.object(dialog, 'available', return_value=True), patch.object(
                dialog, 'complete', return_value=call('status', include_image=True, include_robot=True)):
            await self.session.start_chat('给我看看关节读数和纸面')
        while not q.empty():
            answer = q.get_nowait()
            if answer['type'] == 'answer':
                break
        self.assertIn('J1–J6', answer['text'])
        self.assertEqual(data['vision']['current_image'], answer['frame'])
        self.assertEqual(sim.state, 'paused')
        self.assertEqual(agent.history, [])

    async def test_dify_session_scoping(self):
        room = uuid4()
        path = f'/api/dify/{room}/{uuid4()}/'
        with patch.object(main.config.robot, 'backend', 'simulator'):
            route = await self.client.post(path+'prepare', content='查看当前关节位置')
        self.assertEqual(route.text, 'progress')
        self.assertIn('没有关节', (await self.client.post(path+'progress')).text)
        data = (await self.client.get(path+'status?include_robot=true')).json()
        self.assertNotEqual(data['task_id'], self.agent.task_id)
        self.assertIsNone(data['robot'])
        stale = await self.client.get(f'/api/dify/{room}/{uuid4()}/status')
        self.assertEqual(stale.status_code, 409)
