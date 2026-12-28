import unittest
from capabilities.drawing.inksteps import prepare, sample, Engine, ROOT
from hardware.simulator import Simulator
from providers.dialog import local, decode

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
        self.assertIsNone(local('不要继续'))
        self.assertIsNone(local('我想画小猫'))
        with self.assertRaises(ValueError):
            decode({'tool_calls':[{'function':{'name':'shell','arguments':'{}'}}]})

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

    async def test_progress_and_intent(self):
        from core.agent import Agent
        a = Agent()
        await a.talk('开始画')
        a.sim.advance(5000)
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
        requests = []
        async def endpoint(reader,writer):
            head = await reader.readuntil(b'\r\n\r\n')
            size = int(head.lower().split(b'content-length: ')[1].split()[0])
            requests.append(json.loads(await reader.readexactly(size)))
            # DeepSeek Harness returned this action in a separate decision test.
            body = b'{"choices":[{"message":{"tool_calls":[{"type":"function","function":{"name":"slower","arguments":"{}"}}]}}]}'
            writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n'+body)
            await writer.drain()
            writer.close()
        server = await asyncio.start_server(endpoint,'127.0.0.1',0)
        async with server:
            port = server.sockets[0].getsockname()[1]
            with patch.object(dialog,'KEY','test'), patch.dict(os.environ,CHAT_URL=f'http://127.0.0.1:{port}',NO_PROXY='127.0.0.1'):
                a = Agent()
                a.command('start')
                answer = await a.talk('画笔像在跑步，我来不及跟着描啦，能放缓一些吗？')
                self.assertIn('0.5',answer)
                self.assertEqual(a.sim.speed,.5)
                self.assertNotIn('points',str(requests))
                self.assertIn('slower',[t['function']['name'] for t in requests[0]['tools']])
