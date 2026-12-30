import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from capabilities.drawing.plans import Plans
from capabilities.drawing.prompts import PromptCache
from capabilities.drawing.sketch import Sketch
from core.session import Session
from providers import dialog

TRACE = [dict(part='气球', group=1, points=[[1, 2], [3, 4]], ms=[0, 10])]
NEW_TRACE = [dict(part='太阳', group=1, points=[[2, 3], [4, 5]], ms=[0, 20])]


class SessionRaceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.prompt_cache = PromptCache(Path(tmp.name)/'prompts.json')

    async def test_expired_load_does_not_stick_planning(self):
        release = asyncio.Event()
        async def infer(data):
            await release.wait()
            return {'trace': TRACE}
        cache = Plans(infer)
        s = Session(cache, prompt_cache=self.prompt_cache)
        self.addAsyncCleanup(s.close)
        q = s.subscribe()
        with patch.object(dialog, 'KEY', ''):
            s.load_sketch(Sketch(title='气球', shapes=[[50, 50, 20]]), '画气球')
            self.assertEqual(s.agent.planning, '气球')
            s.load_key('expired-key')
            # 无效 load 不应取消正在进行的规划，更不能留下卡死的 planning 标记。
            self.assertEqual(s.agent.planning, '气球')
            self.assertIsNotNone(s.planning)
            release.set()
            await asyncio.wait_for(s.planning, 3)
        self.assertEqual(s.agent.name, '气球')
        self.assertIsNone(s.agent.planning)
        self.assertIsNone(s.planning)

    async def test_sample_load_cancels_planning(self):
        release = asyncio.Event()
        async def infer(data):
            await release.wait()
            return {'trace': TRACE}
        cache = Plans(infer)
        s = Session(cache, prompt_cache=self.prompt_cache)
        self.addAsyncCleanup(s.close)
        s.subscribe()
        with patch.object(dialog, 'KEY', ''):
            s.load_sketch(Sketch(title='气球', shapes=[[50, 50, 20]]), '画气球')
            self.assertIsNotNone(s.planning)
            s.load_key('sample')
            self.assertIsNone(s.planning)
            self.assertIsNone(s.agent.planning)
            self.assertEqual(s.agent.name, '圆窗小屋')
            release.set()
            if cache.pending:
                await asyncio.gather(*cache.pending.values())
            await asyncio.sleep(.03)
            self.assertEqual(s.agent.name, '圆窗小屋')

    async def test_load_trace_cancels_replan_and_rejects_active_drawing(self):
        release = asyncio.Event()
        async def infer(data):
            await release.wait()
            return {'trace': TRACE}
        cache = Plans(infer)
        s = Session(cache, prompt_cache=self.prompt_cache)
        self.addAsyncCleanup(s.close)
        s.subscribe()
        s.agent.target = b'old-png'
        s.command('redraw')
        await asyncio.sleep(.01)
        self.assertIsNotNone(s.planning)
        s.load_trace(NEW_TRACE, '新画稿', target=b'new-png')
        self.assertIsNone(s.planning)
        self.assertIsNone(s.agent.planning)
        self.assertEqual(s.agent.name, '新画稿')
        release.set()
        if cache.pending:
            await asyncio.gather(*cache.pending.values())
        await asyncio.sleep(.03)
        self.assertEqual(s.agent.name, '新画稿')
        self.assertEqual(s.agent.sim.strokes, NEW_TRACE)

        s.command('start')
        message = s.load_trace(TRACE, '覆盖', target=b'x')
        self.assertIn('先取消', message)
        self.assertEqual(s.agent.name, '新画稿')

    async def test_offline_fastpath_is_not_written_to_prompt_cache(self):
        cache = Plans(AsyncMock(side_effect=AssertionError('infer should not be called')))
        s = Session(cache, prompt_cache=self.prompt_cache)
        self.addAsyncCleanup(s.close)
        with patch.object(dialog, 'KEY', ''), \
             patch.object(dialog, '_url', return_value='https://example.invalid/chat'):
            self.assertIsInstance(dialog.fastpath('画小猫'), Sketch)
            result = await s.agent.talk('画小猫', prompt_cache=self.prompt_cache)
            self.assertIsInstance(result, Sketch)
            self.assertEqual(self.prompt_cache.entries, {})
            with patch.object(dialog, 'KEY', 'fake'):
                self.assertIsNone(dialog.fastpath('画小猫'))
