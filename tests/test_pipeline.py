import asyncio
import io
import json
import tempfile
import unittest
from visual_fixture import approve, complete as finish_visual
from pathlib import Path
from unittest.mock import AsyncMock, patch

import yaml
from PIL import Image
from starlette.websockets import WebSocketDisconnect

import main
from capabilities.drawing.plans import Plans
from capabilities.drawing.prompts import PromptCache
from capabilities.drawing.sketch import LIBRARY, Sketch, offline_sketch
from core.agent import Agent
from providers import dialog
from settings import config

IMAGE = dict(title='气球', shapes=[[180, 110, 85], [180, 195, 160, 250, 186, 320]])
TRACE = [
    dict(part='气球', group=1, points=[[2, 3], [4, 5]], ms=[0, 60]),
    dict(part='细绳', group=2, points=[[4, 5], [6, 7]], ms=[0, 1000]),
]


class SketchTests(unittest.TestCase):
    def test_image_only(self):
        for bad in ([[9, 10, 40]], [[1, 2, 3, 4]], [[12, 15, 12, 15]],
                    [[10]*5], [[20, 20, 10]]*33, [], [[20, 20, 10], [20, 20, 10]]):
            with self.assertRaises(ValueError):
                Sketch(title='测试', shapes=bad)
        for field in ('group', 'points', 'ms', 'trace', 'action'):
            with self.assertRaises(ValueError):
                Sketch(**IMAGE, **{field: 1})
        self.assertEqual(Sketch(**IMAGE).png(),
                         Sketch(title='图', shapes=IMAGE['shapes'][::-1]).png())
        self.assertIsNone(dialog.local('画小屋'))
        self.assertIsNone(offline_sketch('不要画小猫'))

    def test_dify_contract(self):
        root = Path(__file__).resolve().parents[1]/'docs/dify'
        for file in root.rglob('*.yml'):
            workflow = yaml.safe_load(file.read_text())['workflow']
            graph = workflow['graph']
            nodes = {n['id']: n['data'] for n in graph['nodes']}
            for edge in graph['edges']:
                self.assertIn(edge['source'], nodes)
                self.assertIn(edge['target'], nodes)
            for node in nodes.values():
                if node['type'] == 'code':
                    compile(node['code'], node['title'], 'exec')
            if file.name == 'local-studio.yml':
                self.assertFalse(any(node['type'] == 'llm' for node in nodes.values()))
                self.assertNotIn('deepseek', file.read_text().lower())
                urls = [node.get('url', '') for node in nodes.values()
                        if node['type'] == 'http-request']
                self.assertTrue(any(url.endswith('/prepare') for url in urls))
                self.assertTrue(any(url.endswith('/llm') for url in urls))
                self.assertTrue(any(url.endswith('/decision') for url in urls))
                self.assertTrue(any(url.endswith('/call') for url in urls))
                self.assertTrue(all(url.startswith('http://127.0.0.1:8765/') for url in urls))
                for endpoint in ('plan', 'load', 'control', 'progress', 'memory', 'reply', 'capture', 'verdict', 'timeline'):
                    self.assertTrue(any(url.split('?')[0].endswith('/'+endpoint) for url in urls))
                reachable = {key for key, node in nodes.items() if node['type'] == 'start'}
                for _ in nodes:
                    reachable.update(edge['target'] for edge in graph['edges'] if edge['source'] in reachable)
                self.assertEqual(reachable, set(nodes))
                for key, node in nodes.items():
                    if node['type'] == 'if-else':
                        handles = {edge['sourceHandle'] for edge in graph['edges'] if edge['source'] == key}
                        for case in node['cases']:
                            self.assertIn(case['case_id'], handles)


class Socket:
    headers = {'host': 'localhost'}

    def __init__(self):
        self.inbox = asyncio.Queue()
        self.outbox = asyncio.Queue()

    async def accept(self):
        pass

    async def receive_json(self):
        msg = await self.inbox.get()
        if msg is None:
            raise WebSocketDisconnect()
        return msg

    async def send_json(self, msg):
        await self.outbox.put(msg)

    async def until(self, kind, **fields):
        async with asyncio.timeout(3):
            while True:
                m = await self.outbox.get()
                if m['type'] == kind and all(m.get(k) == v for k,v in fields.items()):
                    return m


class Pipeline(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from visual_fixture import inspect
        self.enterContext(patch("providers.visual.inspect", inspect))
        self.enterContext(patch.object(main.config.memory, "enabled", False))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.prompt_cache = PromptCache(Path(self.tmp.name)/'prompts.json')
        self.patchers = []
        self.ws = None
        self.task = None

    async def start(self, cache):
        main.default_session = None
        self.patchers = [
            patch.object(main, 'cache', cache),
            patch.object(main, 'prompt_cache', self.prompt_cache),
        ]
        for p in self.patchers:
            p.start()
        self.ws = Socket()
        self.task = asyncio.create_task(main.websocket(self.ws))
        self.send = self.ws.inbox.put_nowait
        self.initial = await self.ws.until('plan')
        self.addAsyncCleanup(self._cleanup)

    async def _cleanup(self):
        if self.ws and self.task and not self.task.done():
            self.send(None)
            try:
                await asyncio.wait_for(self.task, 3)
            except Exception:
                self.task.cancel()
        if main.default_session:
            await main.default_session.close()
            main.default_session = None
        for p in self.patchers:
            p.stop()

    async def test_model_png_plan_robot_feedback(self):
        async def infer(data):
            with Image.open(io.BytesIO(data)) as img:
                self.assertEqual((img.format, img.size, img.getextrema()), ('PNG', (360,360), (0,255)))
            return {'trace':TRACE}

        calls = []
        async def complete(messages, **options):
            calls.append((messages, options))
            return dict(tool_calls=[dict(function=dict(name='sketch',arguments=json.dumps(IMAGE)))])

        await self.start(Plans(infer))
        with patch.object(dialog,'KEY','fake'), patch.object(dialog,'complete',complete), \
             patch.object(config.model,'progress_feedback',False):
            self.send(dict(type='chat', text='帮我画一只带细绳的气球'))
            ack = await self.ws.until('answer')
            self.assertIn('我先想一下「气球」', ack['text'])
            plan = await self.ws.until('plan')
            self.assertEqual(plan['strokes'], TRACE)
            self.assertEqual(plan['state'], 'ready')
            self.assertNotEqual(self.initial['task_id'], plan['task_id'])
            self.assertEqual(plan['outline'], [
                dict(group=1, label='气球', text='', stroke_count=1),
                dict(group=2, label='细绳', text='', stroke_count=1)])
            self.assertNotIn('points', str(calls))
            self.assertNotIn('"ms"', str(calls[0][0][0]['content']))
            names = [t['function']['name'] for t in calls[0][1]['tools']]
            self.assertEqual(names, ['draw_control','state','redraw','sketch','use_skill'])

            self.send(dict(type='cmd',action='teach'))
            await self.ws.until('tick',teaching=True)
            self.send(dict(type='cmd',action='start'))
            await self.ws.until('group_completed',group_id=1,index=1,part='气球')
            answer = await self.ws.until('answer')
            self.assertEqual(answer['text'], '气球画好了，说“继续”开始下一步。')
            self.assertEqual(len(calls), 1)  # 本地讲解优先，不额外请求模型

            self.send(dict(type='sketch',image=IMAGE))
            self.assertIn('先取消',(await self.ws.until('answer'))['text'])

    async def test_cloud_narration_optional(self):
        cache = Plans(AsyncMock(return_value={'trace':TRACE}))
        narrate = AsyncMock(return_value='云端讲解：气球鼓起来了。')
        await self.start(cache)
        with patch.object(dialog,'KEY','fake'), patch.object(dialog,'narrate',narrate), \
             patch.object(config.model,'progress_feedback',True):
            self.send(dict(type='sketch',image=IMAGE))
            await self.ws.until('plan')
            await self.ws.until('answer')
            self.send(dict(type='cmd',action='start'))
            await self.ws.until('group_completed')
            answer = await self.ws.until('answer')
            self.assertEqual(answer['text'], '云端讲解：气球鼓起来了。')
            report = narrate.await_args.args[0]
            self.assertEqual((report['completed_part'], report['part'], report['state']),
                             ('气球', '细绳', 'drawing'))
            self.assertIn('outline', report)
            self.assertNotIn('points', report)

    async def test_cancel_planning(self):
        release = asyncio.Event()
        async def infer(data):
            await release.wait()
            return {'trace':TRACE}
        cache = Plans(infer)
        await self.start(cache)
        with patch.object(dialog,'KEY',''):
            self.send(dict(type='sketch',image=IMAGE))
            await self.ws.until('tick',planning='气球')
            self.send(dict(type='chat',text='开始画'))
            self.assertIn('正在规划',(await self.ws.until('answer'))['text'])
            self.send(dict(type='cmd',action='cancel'))
            self.assertIn('取消规划',(await self.ws.until('answer'))['text'])
            release.set()
            await asyncio.gather(*cache.pending.values())
            await asyncio.sleep(.05)
            self.send(dict(type='cmd',action='status'))
            self.assertIn('0/20',(await self.ws.until('answer'))['text'])

    async def test_late_feedback_cannot_block_or_override_pause(self):
        started = asyncio.Event()
        interrupted = asyncio.Event()

        async def slow_feedback(report):
            started.set()
            try:
                await asyncio.sleep(20)
            except asyncio.CancelledError:
                interrupted.set()
                return '过期的讲解'

        cache = Plans(AsyncMock(return_value={'trace':TRACE}))
        await self.start(cache)
        with patch.object(dialog, 'KEY', 'fake'), patch.object(dialog, 'narrate', slow_feedback), \
             patch.object(config.model, 'progress_feedback', True):
            self.send(dict(type='sketch', image=IMAGE))
            await self.ws.until('plan')
            await self.ws.until('answer')
            self.send(dict(type='cmd', action='start'))
            await self.ws.until('group_completed')
            await asyncio.wait_for(started.wait(), 1)
            self.send(dict(type='chat', text='暂停'))
            self.assertIn('已暂停', (await self.ws.until('answer'))['text'])
            await self.ws.until('tick', state='paused')
            await asyncio.wait_for(interrupted.wait(), 1)
            self.send(dict(type='cmd', action='status'))
            self.assertIn('1/2', (await self.ws.until('answer'))['text'])

    async def test_offline_feedback_and_stale_task(self):
        agent = Agent()
        agent.command('start')
        old = agent.task_id
        events = finish_visual(agent)
        self.assertEqual([m['index'] for m in events if m['type']=='stroke_completed'],list(range(1,21)))
        with patch.object(dialog,'KEY','fake'), patch.object(config.model,'progress_feedback',False), \
             patch.object(dialog,'narrate',AsyncMock(side_effect=AssertionError('cloud narrate called'))):
            self.assertIn('20 笔',await agent.feedback())
        agent.command('start')
        self.assertNotEqual(old,agent.task_id)

    async def test_redraw_replans_and_resets_progress(self):
        calls = []
        async def infer(data):
            calls.append(data)
            return {'trace': TRACE}
        cache = Plans(infer)
        await self.start(cache)
        with patch.object(dialog, 'KEY', ''):
            self.send(dict(type='chat', text='重新画'))
            first = await self.ws.until('answer')
            self.assertIn('重新规划', first['text'])
            plan = await self.ws.until('plan')
            self.assertEqual((plan['state'], plan['index']), ('ready', 0))
            self.assertEqual(len(calls), 1)
            self.assertNotEqual(plan['task_id'], self.initial['task_id'])
            self.send(dict(type='cmd', action='redraw'))
            second = await self.ws.until('plan')
            self.assertEqual((second['state'], second['index']), ('ready', 0))
            self.assertNotEqual(second['task_id'], plan['task_id'])
            self.assertEqual(len(calls), 2)

    async def test_ws_prompt_cache_skips_model(self):
        cache = Plans(AsyncMock(return_value={'trace':TRACE}))
        complete = AsyncMock(return_value={'tool_calls': [{'function': {
            'name': 'sketch', 'arguments': json.dumps(IMAGE)}}]})
        await self.start(cache)
        with patch.object(dialog, 'KEY', 'fake'), patch.object(dialog, 'complete', complete):
            for _ in range(2):
                self.send(dict(type='chat', text='画一只带细绳的气球'))
                await self.ws.until('answer')
                plan = await self.ws.until('plan')
                self.assertEqual(plan['name'], '气球')
            self.assertEqual(complete.await_count, 1)

    async def test_reconnect_keeps_state_and_playback(self):
        cache = Plans(AsyncMock(return_value={'trace':TRACE}))
        await self.start(cache)
        with patch.object(dialog, 'KEY', ''):
            self.send(dict(type='sketch', image=IMAGE))
            await self.ws.until('plan')
            self.send(dict(type='cmd', action='start'))
            await self.ws.until('tick', state='drawing')
            self.send(None)
            await asyncio.wait_for(self.task, 3)
            self.task = None
            await asyncio.sleep(.25)
            ws2 = Socket()
            self.ws = ws2
            self.task = asyncio.create_task(main.websocket(ws2))
            state = await ws2.until('plan')
            self.assertEqual(state['state'], 'drawing')
            self.assertGreaterEqual(state['index'], 1)
            self.assertFalse(main.default_session._closed)
