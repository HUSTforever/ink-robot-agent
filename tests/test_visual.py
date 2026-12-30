import asyncio
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

from core.agent import Agent
from core.session import Session
from providers import dialog, visual
from providers.dify import Board
from providers.visual import Verdict
from robot_tools.canvas import Canvas


def trace(ms=30):
    return [dict(group=i, part='线', points=[[10, y], [80, y]], ms=[0, ms])
            for i, y in enumerate((10, 30))]


class VisualTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(dialog, 'KEY', 'fake'))
        self.wiki = Mock()
        self.agent = Agent(wiki=self.wiki)
        self.session = Session(None, agent=self.agent)
        self.agent.load(trace(), '两条线')
        self.addAsyncCleanup(self.session.close)
        self.queue = self.session.subscribe()

    async def wait_phase(self, phase):
        async with asyncio.timeout(3):
            while True:
                msg = await self.queue.get()
                if msg['type'] == 'tick' and (msg.get('visual') or {}).get('phase') == phase:
                    return msg

    async def test_full_loop_verifies_before_archiving(self):
        async def decide(strokes, index, elapsed, frame):
            self.wiki.archive.assert_not_called()
            self.assertEqual(frame.getpixel((40, 30)), 0 if index == 2 else 255)
            self.assertEqual(frame.getpixel((40, 10)), 0 if index else 255)
            return Verdict(action='finish' if index == 2 else 'draw_group', observation='一致')
        with patch.object(visual, 'inspect', side_effect=decide) as model:
            await self.session.start_chat('视觉绘画')
            msg = await self.wait_phase('verified')
            self.assertEqual(msg['state'], 'completed')
            self.assertIn('data:image/png', msg['frame'])
            self.assertEqual(model.await_count, 3)
            await self.session.close()
            self.wiki.archive.assert_called_once()
            self.assertNotIn('frame', self.wiki.archive.call_args.args[0])

    async def test_late_reply_cannot_resume(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def slow(*args):
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
            return Verdict(action='draw_group', observation='旧回复')

        with patch.object(visual, 'inspect', slow):
            self.session.command('visual')
            await asyncio.wait_for(started.wait(), 1)
            await self.session.start_chat('停止绘画')
            release.set()
            await asyncio.sleep(.1)
            self.assertEqual(self.agent.visual.phase, 'paused')
            self.assertEqual(self.agent.sim.index, 0)
            self.assertEqual(self.agent.visual.observation, '')
            self.session.command('cancel')
            self.assertEqual(self.agent.sim.state, 'cancelled')

    async def test_pause_mid_stroke_then_review_same_frame(self):
        self.agent.load(trace(1500), '两条线')
        with patch.object(visual, 'inspect', return_value=Verdict(
                action='draw_group', observation='一致')) as model:
            self.session.command('visual')
            await self.wait_phase('drawing')
            await asyncio.sleep(.18)
            self.session.command('pause')
            await self.wait_phase("paused")
            elapsed = self.agent.sim.elapsed
            self.assertGreater(elapsed, 0)
            await asyncio.sleep(.1)
            self.assertEqual(self.agent.sim.elapsed, elapsed)
            self.session.command('resume')
            await self.wait_phase('drawing')
            self.assertEqual(model.await_args.args[2], elapsed)
            self.assertEqual(model.await_args.args[3].getextrema(), (0, 255))

    async def test_invalid_or_timeout_never_falls_back_to_playback(self):
        with patch.object(dialog, 'complete', AsyncMock(side_effect=[
                {'content':'{"action":"finish","observation":"提前完成"}'}, TimeoutError()])):
            self.session.command('visual')
            await self.wait_phase('paused')
            self.session.command('resume')
            await self.wait_phase('paused')
            self.assertEqual(self.agent.sim.index, 0)
            self.wiki.archive.assert_not_called()

    async def test_model_receives_both_images_and_owns_judgment(self):
        with patch.object(dialog, 'complete', AsyncMock(return_value={
                'content':'{"action":"draw_group","observation":"一致"}'})) as model:
            result = await visual.inspect(trace(), 1, 0, Canvas().image)
            self.assertEqual(result.action, 'draw_group')
            blocks = model.await_args.args[0][0]['content']
            self.assertNotEqual(blocks[1], blocks[2])
            self.assertNotIn('points', str(blocks))

    async def test_dify_final_pause_not_archived_until_rechecked(self):
        board = Board(None)
        await board.session.close()
        board.session = self.session
        self.agent.load(trace()[:1], '线')
        with patch.object(visual, 'inspect', side_effect=[
                Verdict(action='draw_group', observation='空白'),
                Verdict(action='pause', observation='需要复核'),
                Verdict(action='finish', observation='完整')]):
            self.assertEqual(board.prepare('1', '自主绘画'), 'control')
            self.session.command(board.action)
            await self.wait_phase('paused')
            self.assertEqual(self.agent.sim.index, 1)
            self.wiki.archive.assert_not_called()
            self.session.command('resume')
            await self.wait_phase('verified')

    async def test_pause_is_not_lost_to_next_message(self):
        self.session.command('visual')
        self.session.start_chat('停下来')
        self.assertEqual(self.agent.visual.phase, 'paused')
        await self.session.start_chat('画到哪了')
        self.assertEqual(self.agent.visual.phase, 'paused')
        self.assertEqual(self.agent.sim.index, 0)

    async def test_start_and_single_stroke_checkpoint_within_group(self):
        self.agent.sim.strokes[1]['group'] = 0
        with patch.object(visual, 'inspect', side_effect=[
                Verdict(action='draw_stroke', observation='画一笔复查'),
                Verdict(action='pause', observation='停止')]) as model:
            self.session.command('start')
            self.assertEqual(self.agent.visual.phase, 'checking')
            await self.wait_phase('paused')
            self.assertEqual([args.args[1] for args in model.await_args_list], [0, 1])
            self.assertEqual(self.agent.sim.index, 1)
            self.wiki.archive.assert_not_called()

    async def test_local_multimodal_http(self):
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        self.enterContext(patch('settings.RUN', Path(self.enterContext(TemporaryDirectory()))))
        requests = []

        async def serve(reader, writer):
            head = await reader.readuntil(b'\r\n\r\n')
            size = int(head.lower().split(b'content-length: ')[1].split()[0])
            requests.append((head, json.loads(await reader.readexactly(size))))
            reply = json.dumps(dict(choices=[dict(message=dict(content=json.dumps(
                dict(action='pause', observation='测试暂停'))))])).encode()
            writer.write(f'HTTP/1.1 200 OK\r\nContent-Length: {len(reply)}\r\nConnection: close\r\n\r\n'.encode()+reply)
            await writer.drain()
            writer.close()

        async with await asyncio.start_server(serve, '127.0.0.1', 0) as server:
            url = f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/chat/completions'
            with patch.dict(os.environ, LLM_URL=url, LLM_MODEL='local-vlm'), patch.object(dialog, 'KEY', ''):
                self.session.command('start')
                await self.wait_phase('paused')
            headers, req = requests[0]
            self.assertNotIn(b'Authorization', headers)
            self.assertEqual(req['model'], 'local-vlm')
            self.assertEqual([b['type'] for b in req['messages'][0]['content']], ['text', 'image_url', 'image_url'])
            self.assertEqual(self.agent.visual.observation, '测试暂停')
