import unittest
from visual_fixture import approve, complete as finish_visual
from capabilities.drawing.inksteps import prepare, sample, Engine, ROOT
from robot_tools.player import Simulator
from providers.dialog import local, decode, valid_action

class Demo(unittest.IsolatedAsyncioTestCase):
    def test_png(self):
        with self.assertRaises(ValueError):
            prepare(b'bad')

    async def test_engine(self):
        engine = Engine()
        try:
            data = prepare((ROOT/'blind/69880a4f306d.png').read_bytes())
            strokes = await engine.run(data)
            self.assertEqual(len(strokes),20)
            self.assertEqual(strokes[0]['part'],'屋顶')
        finally:
            await engine.close()

    def test_play(self):
        s = Simulator(sample())
        s.control('start')
        s.advance(100)
        s.control('pause')
        s.advance(4000)
        self.assertEqual(s.elapsed,100)
        s.control('resume')
        events = s.advance(100000)
        self.assertEqual(events.count('stroke_completed'),20)
        self.assertEqual(events.count('group_completed'),5)
        self.assertEqual(s.state,'completed')
        self.assertEqual(s.advance(500),[])

    def test_cancel(self):
        s = Simulator(sample())
        s.control('start')
        s.control('cancel')
        s.control('resume')
        self.assertEqual(s.advance(10000),[])
        self.assertEqual(s.state,'cancelled')

    def test_tools(self):
        self.assertEqual(local('等一下，先暂停。'),'pause')
        self.assertEqual(local('继续画吧'),'resume')
        self.assertEqual(local('画第一步'),'step')
        self.assertEqual(local('一步一步画'),'step')
        for text in ('全部画完', '一口气画完', '把剩下的都画完'):
            self.assertEqual(local(text),'finish')
        self.assertIsNone(local('不要继续'))
        self.assertIsNone(local('不要全部画完'))
        self.assertIsNone(local('我想画小猫'))
        with self.assertRaises(ValueError):
            decode({'tool_calls':[{'function':{'name':'shell','arguments':'{}'}}]})
        self.assertEqual(decode({'tool_calls':[{'function':{
            'name':'draw_control','arguments':'{"action":"draw_all"}'}}]}), ('finish', ''))
        self.assertEqual(decode({'tool_calls':[{'function':{
            'name':'draw_control','arguments':'{"action":"pause"}'}}]}), ('pause', ''))
        self.assertEqual(decode({'tool_calls':[{'function':{
            'name':'state','arguments':'{}'}}]}), ('state', ''))
        with self.assertRaises(ValueError):
            decode({'tool_calls':[{'function':{
                'name':'draw_control','arguments':'{"action":"hack"}'}}]})
        with self.assertRaises(ValueError):
            decode({'tool_calls':[{'function':{
                'name':'draw_control','arguments':'{"action":"pause","x":1}'}}]})
        with self.assertRaises(ValueError):
            decode({'tool_calls':[None]})
        with self.assertRaises(ValueError):
            decode({'tool_calls':[{'function':None}]})
        self.assertFalse(valid_action('draw_control'))
        self.assertTrue(valid_action('draw_all'))
        self.assertTrue(valid_action('pause'))

class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_stale(self):
        from core.agent import Agent
        a = Agent()
        rev = a.rev
        a.command('start')
        a.command('pause')
        self.assertEqual(a.apply_reply(rev,'resume',''),None)
        self.assertEqual(a.sim.state,'paused')

    def test_teaching(self):
        s = Simulator(sample())
        s.control('teach')
        s.control('start')
        self.assertEqual(s.advance(10000),['stroke_completed','stroke_completed','group_completed'])
        self.assertEqual((s.index,s.state),(2,'paused'))

    def test_auto_and_finish_close_the_loop(self):
        s = Simulator(sample())
        s.control('teach')
        s.control('start')
        s.advance(10000)
        s.control('auto')
        self.assertEqual((s.state, s.teaching), ('drawing', False))
        s.advance(100000)
        self.assertEqual(s.state, 'completed')

        ready = Simulator(sample())
        ready.control('teach')
        ready.control('finish')
        self.assertEqual((ready.state, ready.teaching), ('drawing', False))
        ready.advance(100000)
        self.assertEqual(ready.state, 'completed')

        paused = Simulator(sample())
        paused.control('teach')
        paused.control('start')
        paused.advance(10000)
        paused.control('finish')
        self.assertEqual((paused.state, paused.teaching), ('drawing', False))
        paused.advance(100000)
        self.assertEqual(paused.state, 'completed')

    def test_step_draws_one_group_and_waits(self):
        s = Simulator(sample())
        s.control('step')
        self.assertEqual((s.state, s.teaching), ('drawing', True))
        self.assertEqual(s.advance(10000), ['stroke_completed','stroke_completed','group_completed'])
        self.assertEqual((s.index, s.state, s.teaching), (2, 'paused', True))
        s.control('step')
        self.assertEqual((s.state, s.teaching), ('drawing', True))
        s.advance(10000)
        self.assertEqual((s.state, s.teaching), ('paused', True))

    async def test_agent_finish_from_teaching_pause(self):
        from core.agent import Agent
        a = Agent()
        a.command('teach')
        a.command('start')
        approve(a)
        list(a.advance(10000))
        self.assertEqual((a.sim.state, a.sim.teaching), ('paused', True))
        approve(a)
        self.assertIn('核对', a.command('finish'))
        approve(a)
        self.assertEqual((a.sim.state, a.sim.teaching), ('drawing', False))
        finish_visual(a)
        self.assertEqual(a.sim.state, 'completed')

        b = Agent()
        b.command('teach')
        b.command('start')
        approve(b)
        list(b.advance(10000))
        approve(b)
        self.assertIn('核对', b.command('auto'))
        approve(b)
        self.assertEqual((b.sim.state, b.sim.teaching), ('drawing', False))

    async def test_agent_step_starts_and_continues_one_group(self):
        from core.agent import Agent
        a = Agent()
        self.assertIn('检查', a.command('step'))
        approve(a)
        self.assertEqual((a.sim.state, a.sim.teaching), ('drawing', True))
        list(a.advance(10000))
        self.assertEqual((a.sim.state, a.sim.teaching), ('paused', True))
        approve(a)
        self.assertIn('核对', a.command('step'))
        approve(a)
        self.assertEqual((a.sim.state, a.sim.teaching), ('drawing', True))
        list(a.advance(10000))
        self.assertEqual((a.sim.state, a.sim.teaching), ('paused', True))

    async def test_progress_and_intent(self):
        from core.agent import Agent
        a = Agent()
        await a.talk('开始画')
        approve(a)
        list(a.advance(5000))
        if a.visual.phase == 'checking':
            approve(a)
        self.assertIn('墙面',await a.talk('画到哪了'))
        await a.talk('我跟不上了，能慢一点吗？')
        self.assertEqual(a.sim.speed,.5)
        await a.talk('别暂停')
        self.assertEqual(a.sim.state,'drawing')

    async def test_model_transport(self):
        import asyncio, json, os
        from unittest.mock import patch
        from core.agent import Agent
        from providers import dialog
        from pathlib import Path
        from tempfile import TemporaryDirectory
        self.enterContext(patch('settings.RUN', Path(self.enterContext(TemporaryDirectory()))))
        requests = []
        async def endpoint(reader,writer):
            head = await reader.readuntil(b'\r\n\r\n')
            size = int(head.lower().split(b'content-length: ')[1].split()[0])
            requests.append(json.loads(await reader.readexactly(size)))
            body = b'{"choices":[{"message":{"tool_calls":[{"type":"function","function":{"name":"stop","arguments":"{}"}}]}}]}'
            writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n'+body)
            await writer.drain()
            writer.close()
        server = await asyncio.start_server(endpoint,'127.0.0.1',0)
        async with server:
            port = server.sockets[0].getsockname()[1]
            with patch.object(dialog,'KEY','test'), patch.dict(os.environ,CHAT_URL=f'http://127.0.0.1:{port}',NO_PROXY='127.0.0.1'):
                a = Agent()
                a.command('start')
                answer = await a.talk('别继续了，直接帮我取消这次绘画')
                self.assertIn('取消',answer)
                self.assertEqual(a.sim.state,'cancelled')
                self.assertNotIn('points',str(requests))
                names = [t['function']['name'] for t in requests[0]['tools']]
                self.assertEqual(names, ['draw_control','state','redraw','sketch','use_skill'])
                system = requests[0]['messages'][0]['content']
                self.assertIn('outline', system)
                self.assertNotIn('"points"', system)
                self.assertNotIn('"ms"', system)
                self.assertNotIn('旧工具', system)
