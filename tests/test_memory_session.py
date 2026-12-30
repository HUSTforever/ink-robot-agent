import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from core.agent import Agent
from core.session import Session
from memory.wiki import Wiki
from providers import dialog
from providers.dify import Board


def call(name, **args):
    return dict(role='assistant', content=None, reasoning_content='temporary',
                tool_calls=[dict(id='id-'+name, type='function', function=dict(
                    name=name, arguments=json.dumps(args)))])


class MemorySession(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from visual_fixture import inspect
        self.enterContext(patch("providers.visual.inspect", inspect))
        self.enterContext(patch.object(dialog, '_url', return_value='http://localhost:1234'))
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.wiki = Wiki('test', Path(tmp.name))
        self.wiki.root.mkdir()
        (self.wiki.root / 'profile.md').write_text('喜欢海豚', encoding='utf8')

    async def test_completed_only(self):
        session = Session(None, agent=Agent(wiki=self.wiki))
        queue = session.subscribe()
        session.load_trace([dict(group=1, part='鱼', points=[[1, 2], [3, 4]], ms=[0, 5])], '小鱼')
        session.command('start')
        session.command('cancel')
        self.assertFalse(self.wiki.opening()['index'])
        session.command('start')
        async with asyncio.timeout(2):
            while (await queue.get())['type'] != 'drawing_completed':
                pass
        await session.close()
        self.assertIn('小鱼', self.wiki.opening()['index'])
        self.assertNotIn('points', self.wiki.search_wiki('小鱼'))

    async def test_memory_tool_loop(self):
        agent = Agent(wiki=self.wiki)
        complete = AsyncMock(side_effect=[
            call('search_wiki', keyword='海豚'), call('read_wiki', rel_path='profile.md'),
            dict(content='你喜欢海豚。')])
        with patch.object(dialog, 'KEY', 'fake'), patch.object(dialog, 'complete', complete):
            self.assertIn('海豚', await agent.talk('我喜欢什么？'))
        last = complete.await_args.kwargs
        self.assertEqual(complete.await_count, 3)
        self.assertEqual(last['messages'][-1]['content'], '喜欢海豚')
        self.assertEqual(last['messages'][-2]['reasoning_content'], 'temporary')
        self.assertNotIn('temporary', str(agent.history))
        self.assertNotIn('points', str(last))
        self.assertNotIn('read_wiki', str(last['tools']))

    async def test_repeated_tool_cannot_loop(self):
        complete = AsyncMock(return_value=call('read_wiki', rel_path='profile.md'))
        with patch.object(dialog, 'complete', complete), self.assertRaises(ValueError):
            await dialog.model_turn('回忆', {}, [], wiki=self.wiki)
        self.assertEqual(complete.await_count, 3)

    async def test_dify_pauses_before_control_request(self):
        board = Board(None)
        self.addAsyncCleanup(board.session.close)
        board.session.command('start')
        self.assertEqual(board.prepare('run', '停！画错了！'), 'control')
        self.assertEqual(board.session.agent.sim.state, 'paused')
        self.assertIn('暂停', board.immediate_reply)

    async def test_superseded_request_stops_before_wiki(self):
        active = True

        async def superseded(**kwargs):
            nonlocal active
            active = False
            return call('search_wiki', keyword='海豚')

        with patch.object(dialog, 'complete', superseded), patch.object(self.wiki, 'search_wiki') as search:
            msg = await dialog.model_turn('以前', {}, [], wiki=self.wiki, current=lambda: active)
            self.assertEqual(msg, {'error': 'stale'})
            search.assert_not_called()

    async def test_remote_does_not_receive_wiki_by_default(self):
        with patch.object(dialog, '_url', return_value='https://example.invalid/chat'), \
             patch.object(dialog, 'complete', AsyncMock(return_value={'content': '好'})) as model:
            await dialog.model_turn('以前', {}, [], wiki=self.wiki)
            self.assertNotIn('海豚', str(model.await_args))
            self.assertNotIn('read_wiki', str(model.await_args))

    async def test_pause_retry_does_not_pause_again(self):
        from fastapi import HTTPException
        board = Board(None)
        self.addAsyncCleanup(board.session.close)
        board.session.command('start')
        board.prepare('pause-1', '暂停')
        board.session.command('resume')
        await asyncio.sleep(.01)
        with self.assertRaises(HTTPException) as exc:
            board.prepare('pause-1', '暂停')
        self.assertEqual(exc.exception.status_code, 409)
        self.assertEqual(board.session.agent.sim.state, 'drawing')
