import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from core.agent import Agent
from core.session import Session
from providers import dialog, visual
from robot_tools.canvas import Canvas
from settings import config, load


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(dialog, '_url', return_value='http://localhost:1/chat'))
        self.enterContext(patch.object(dialog, 'KEY', 'private-key'))
        self.enterContext(patch('settings.RUN', self.root))
        self.enterContext(patch.object(config.model, 'timeout', 60))
        self.enterContext(patch.object(config.model, 'visual_timeout', 30))
        self.requests = []
        self.status = 200
        self.body = dict(choices=[dict(message=dict(content='你好', reasoning_content='private-reasoning'))],
                         usage=dict(prompt_tokens=23, completion_tokens=19,
                                    completion_tokens_details=dict(reasoning_tokens=15)))

        async def transport(_, request):
            self.requests.append(request)
            return httpx.Response(self.status, json=self.body, request=request)

        self.enterContext(patch.object(httpx.AsyncHTTPTransport, 'handle_async_request', transport))

    def records(self):
        path = self.root/'model-requests.jsonl'
        self.assertTrue(path.exists())
        data = path.read_text()
        self.assertNotIn('private-', data)
        return [json.loads(line) for line in data.splitlines()]

    async def test_separate_deadlines_and_token_counts(self):
        self.assertEqual(await Agent().talk('private-text'), '你好')
        self.body = dict(choices=[dict(message=dict(content='{"action":"pause","observation":"等待"}'))])
        await visual.inspect([], 0, 0, Canvas().image)
        await dialog.narrate({})
        self.assertEqual([r.extensions['timeout']['read'] for r in self.requests], [60, 30, 2.5])
        rows = self.records()
        self.assertEqual([r['stage'] for r in rows], ['chat', 'visual', 'narration'])
        self.assertEqual(rows[0]['outcome'], 'success')
        self.assertEqual(rows[0]['reasoning_tokens'], 15)
        self.assertEqual(rows[0]['completion_tokens'], 19)
        self.assertEqual(rows[0]['prompt_tokens'], 23)
        self.assertIsNone(rows[1]['reasoning_tokens'])
        self.assertGreaterEqual(rows[0]['elapsed_ms'], 0)
        self.assertNotIn('data:image', str(rows))

    async def test_request_failures_have_one_reply_and_no_error_details(self):
        self.body = {'error': {'message': 'private-upstream'}}
        replies = []
        for status in (401, 402, 403, 429, 503):
            self.status = status
            replies.append(await Agent().talk('private-text'))
        for error in (httpx.ReadTimeout, httpx.ConnectError):
            with patch.object(httpx.AsyncClient, 'post', side_effect=error('private-address')):
                replies.append(await Agent().talk('private-text'))
        self.status, self.body = 200, {'choices': [{'message': None}]}
        replies.append(await Agent().talk('private-text'))
        self.assertEqual(set(replies), {'模型暂时不可用，请稍后重试。'})
        rows = self.records()
        self.assertEqual(len(rows), len(replies))
        for row in rows:
            self.assertEqual(row['outcome'], 'failed')
            self.assertNotIn('http_status', row)
            self.assertNotIn('error', row)

    async def test_log_write_failure_does_not_lose_a_reply(self):
        with patch('settings.RUN', self.root/'not-a-directory'):
            (self.root/'not-a-directory').touch()
            with self.assertLogs(level='WARNING'):
                self.assertEqual(await Agent().talk('private-text'), '你好')

    async def test_total_deadline_ends_an_unresponsive_request(self):
        async def stall(*args, **kwargs):
            await asyncio.sleep(1)
        with patch.object(httpx.AsyncClient, 'post', stall), patch.object(config.model, 'timeout', .05):
            async with asyncio.timeout(.6):
                self.assertIn('暂时不可用', await Agent().talk('画一只恐龙'))
        self.assertEqual(self.records()[-1]['outcome'], 'failed')

    async def test_visual_failure_keeps_the_pen_still(self):
        self.status = 429
        session = Session(None)
        self.addAsyncCleanup(session.close)
        session.command('start')
        async with asyncio.timeout(1):
            while session.agent.visual.phase == 'checking':
                await asyncio.sleep(.01)
        self.assertEqual(session.agent.visual.phase, 'paused')
        self.assertIn('核对失败', session.agent.visual.observation)
        self.assertNotIn('频繁', session.agent.visual.observation)
        self.assertEqual(session.agent.sim.index, 0)

    async def test_timer_reconnect_and_interrupt(self):
        session = Session(None)
        self.addAsyncCleanup(session.close)
        queue = session.subscribe()
        entered = asyncio.Event()

        async def stall(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        with patch.object(httpx.AsyncClient, 'post', stall):
            task = session.start_chat('private-text')
            await asyncio.wait_for(entered.wait(), 1)
            await asyncio.sleep(.02)
            self.assertGreater(session.tick_event().get('thinking_ms', 0), 10)
            self.assertTrue(session.plan_event()['thinking'])
            await session.start_chat('暂停')
            with self.assertRaises(asyncio.CancelledError):
                await task
            ticks = []
            while not queue.empty():
                event = queue.get_nowait()
                if event['type'] == 'tick':
                    ticks.append(event)
            self.assertFalse(ticks[-1]['thinking'])
            self.assertEqual(ticks[-1]['thinking_ms'], 0)
        self.assertEqual(self.records()[-1]['outcome'], 'cancelled')

    def test_visual_override_independent_of_chat(self):
        (self.root/'config.yaml').write_text('model: {}')
        with patch.dict(os.environ, {'LLM_TIMEOUT': '48', 'VISUAL_TIMEOUT': '13'}, clear=True):
            model = load(self.root).model
            self.assertEqual(model.timeout, 48)
            self.assertEqual(model.visual_timeout, 13)
