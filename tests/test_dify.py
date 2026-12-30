import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

import main
from providers.dify import Board
from providers import dialog


class DifyFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from visual_fixture import inspect
        self.enterContext(patch("providers.visual.inspect", inspect))
        self.enterContext(patch.object(main.config.memory, "enabled", False))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                        base_url='http://127.0.0.1:8765')
        self.addAsyncCleanup(self.client.aclose)
        self.room = str(uuid4())
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.old_cache_path = main.prompt_cache.path
        main.prompt_cache.path = Path(tmp.name)/'prompts.json'
        main.prompt_cache.clear()
        self.addCleanup(self.restore_cache)
        for attr in ('traces', 'ids', 'images', 'pending'):
            getattr(main.cache, attr).clear()

    def restore_cache(self):
        main.prompt_cache.clear()
        main.prompt_cache.path = self.old_cache_path

    def url(self, text=None):
        base = f'/api/dify/{self.room}/{uuid4()}/'
        return base, text

    async def run_turn(self, text):
        base = f'/api/dify/{self.room}/{uuid4()}/'
        token = (await self.client.post(base+'prepare', content=text)).raise_for_status().text
        if token != 'llm':
            decision = (await self.client.post(base+'decision', content=token)).raise_for_status().text
            return base, token, decision
        return base, token, None

    async def test_fastpath_png_round_trip_and_motion(self):
        fake = AsyncMock(return_value={'trace':[
            dict(group=1, part='头部', ms=[0, 120], points=[[10,20],[20,20]]),
            dict(group=2, part='眼睛', ms=[0, 100], points=[[20,20],[30,30]])]})
        with patch.object(main.cache, 'infer', fake), patch.object(dialog, 'KEY', ''):
            base, token, decision = await self.run_turn('示例小猫')
            self.assertEqual((token, decision), ('sketch', 'sketch'))
            badge = (await self.client.post(base+'call')).text
            self.assertIn('本地离线示例', badge)
            self.assertEqual((await self.client.post(base+'llm', content='示例小猫')).status_code, 409)
            png = await self.client.post(base+'image')
            self.assertEqual(png.headers['content-type'], 'image/png')
            intro = (await self.client.post(base+'intro')).text
            self.assertIn('来看看「小猫」', intro)
            self.assertIn('正在规划', intro)
            plan = await self.client.post('/api/plan?include_trace=false',
                                          content=png.content,headers={'Content-Type':'image/png'})
            self.assertEqual(fake.await_args.args[0], png.content)
            self.assertNotIn('trace', plan.json())
            loaded = await self.client.post(base+'load', json=plan.json())
            self.assertIn('共 2 笔', loaded.text)

            for cmd in ['教学模式', '开始画']:
                action, token, decision = await self.run_turn(cmd)
                self.assertEqual((token, decision), ('control', 'control'))
                self.assertIn('draw_control(action=', (await self.client.post(action+'call')).text)
                (await self.client.post(action+'control')).raise_for_status()
                self.assertEqual((await self.client.post(action+'control')).status_code, 409)
            await asyncio.sleep(.3)
            base, token, decision = await self.run_turn('画到哪了')
            self.assertEqual((token, decision), ('progress', 'progress'))
            self.assertIn('state', (await self.client.post(base+'call')).text)
            report = (await self.client.post(base+'progress')).text
            self.assertIn('1/2', report)
            self.assertIn('刚画完头部', report)
            # A separate Dify conversation owns its own Session and state.
            other_base = f'/api/dify/{uuid4()}/{uuid4()}/'
            await self.client.post(other_base+'prepare', content='画到哪了')
            self.assertIn('0/20', (await self.client.post(other_base+'progress')).text)

    async def test_stale_run_and_unknown_control(self):
        with patch.object(dialog, 'KEY', ''):
            first, _, _ = await self.run_turn('示例小猫')
            second, _, _ = await self.run_turn('示例小鱼')
        self.assertEqual((await self.client.post(first+'image')).status_code, 409)
        self.assertEqual((await self.client.post(second+'control')).status_code, 409)
        self.assertEqual((await self.client.post(second+'prepare', content='取消',
                                                 headers={'Origin':'http://example.org'})).status_code, 403)

    async def test_step_draws_one_group_at_a_time(self):
        fake = AsyncMock(return_value={'trace':[
            dict(group=1, part='花冠', ms=[0, 120], points=[[10,20],[20,20]]),
            dict(group=2, part='花茎', ms=[0, 100], points=[[20,20],[30,30]])]})
        with patch.object(main.cache, 'infer', fake), patch.object(dialog, 'KEY', ''):
            base, token, decision = await self.run_turn('示例花')
            self.assertEqual((token, decision), ('sketch', 'sketch'))
            png = await self.client.post(base+'image')
            plan = await self.client.post('/api/plan?include_trace=false',
                                          content=png.content,headers={'Content-Type':'image/png'})
            await self.client.post(base+'load',json=plan.json())

            first, token, decision = await self.run_turn('画第一步')
            self.assertEqual((token, decision), ('control', 'control'))
            (await self.client.post(first+'control')).raise_for_status()
            await asyncio.sleep(.3)
            progress = (await self.run_turn('画到哪了'))[0]
            report = (await self.client.post(progress+'progress')).text
            self.assertIn('已暂停',report)
            self.assertIn('刚画完花冠',report)
            self.assertIn('1/2',report)

            second, token, decision = await self.run_turn('画第一步')
            self.assertEqual((token, decision), ('control', 'control'))
            (await self.client.post(second+'control')).raise_for_status()
            await asyncio.sleep(.3)
            report = (await self.client.post((await self.run_turn('画到哪了'))[0]+'progress')).text
            self.assertIn('已完成',report)
            self.assertIn('2/2',report)

    async def test_finish_continues_after_teaching_pause(self):
        fake = AsyncMock(return_value={'trace':[
            dict(group=1, part='头部', ms=[0, 120], points=[[10,20],[20,20]]),
            dict(group=2, part='眼睛', ms=[0, 100], points=[[20,20],[30,30]])]})
        with patch.object(main.cache, 'infer', fake), patch.object(dialog, 'KEY', ''):
            base, _, _ = await self.run_turn('示例小鱼')
            png = await self.client.post(base+'image')
            plan = await self.client.post('/api/plan?include_trace=false',
                                          content=png.content,headers={'Content-Type':'image/png'})
            await self.client.post(base+'load',json=plan.json())
            for cmd in ['教学模式','开始画']:
                action, token, decision = await self.run_turn(cmd)
                self.assertEqual((token, decision), ('control','control'))
                (await self.client.post(action+'control')).raise_for_status()
            await asyncio.sleep(.3)
            self.assertIn('1/2', (await self.client.post((await self.run_turn('画到哪了'))[0]+'progress')).text)

            run, token, decision = await self.run_turn('全部画完')
            self.assertEqual((token, decision), ('control','control'))
            self.assertIn('draw_control(action=draw_all)',
                          (await self.client.post(run+'call')).text)
            (await self.client.post(run+'control')).raise_for_status()
            await asyncio.sleep(.3)
            progress = (await self.client.post(run+'progress')).text
            self.assertIn('已完成',progress)
            self.assertIn('2/2',progress)

    async def test_fastpath_skips_model_entirely(self):
        base, token, decision = await self.run_turn('暂停')
        self.assertEqual((token, decision), ('control', 'control'))
        with patch.object(dialog, 'complete',
                          AsyncMock(side_effect=AssertionError('cloud model called'))):
            self.assertEqual((await self.client.post(base+'llm', content='暂停')).status_code, 409)
            badge = (await self.client.post(base+'call')).text
            self.assertIn('draw_control(action=pause)', badge)
            result = await self.client.post(base+'control')
            self.assertEqual(result.status_code, 200)
            self.assertIn('待开始', result.text)

    async def test_model_gateway_payload_and_png_is_local(self):
        base = f'/api/dify/{self.room}/{uuid4()}/'
        call = dict(name='sketch', arguments='{"title":"气球","shapes":[[180,110,85],[180,195,160,250]]}')
        message = dict(tool_calls=[dict(function=call)])
        complete = AsyncMock(return_value=message)
        with patch.object(dialog, 'KEY', 'fake'), patch.object(dialog, 'complete', complete):
            query = '我想画一只带细绳的气球'
            prepared = await self.client.post(base+'prepare', content=query)
            self.assertEqual(prepared.raise_for_status().text, 'llm')
            self.assertEqual((await self.client.post(base+'call')).text, '')
            self.assertEqual(complete.await_count, 0)
            raw = await self.client.post(base+'llm', content=query)
            self.assertEqual(raw.raise_for_status().json(), message)
            payload = complete.await_args.kwargs
            self.assertEqual(payload['messages'][-1]['content'], query)
            self.assertTrue(all(isinstance(m['content'],str) for m in payload['messages']))
            self.assertNotIn('points', raw.text)
            self.assertNotIn('image_url', raw.text)
            names = [t['function']['name'] for t in payload['tools']]
            self.assertEqual(names, ['draw_control','state','redraw','sketch','use_skill'])
            self.assertIn('outline', payload['messages'][0]['content'])
            self.assertNotIn('points', payload['messages'][0]['content'])
            self.assertEqual((await self.client.post(base+'image')).status_code,409)
            response = await self.client.post(base+'decision', content=raw.text)
            self.assertEqual(response.text, 'sketch')
            self.assertEqual((await self.client.post(base+'decision', content=raw.text)).status_code, 409)
            self.assertEqual((await self.client.post(base+'llm', content=query)).status_code, 409)
            self.assertIn('sketch', (await self.client.post(base+'call')).text)
            image = await self.client.post(base+'image')
            self.assertEqual(image.headers['content-type'],'image/png')
            self.assertIn('正在规划', (await self.client.post(base+'intro')).text)

    async def test_timeout_uses_same_reply_as_other_failures(self):
        with patch.object(dialog, 'KEY', 'fake'), patch.object(
                dialog, 'complete', side_effect=httpx.ReadTimeout('private-url')):
            base, token, _ = await self.run_turn('画一只恐龙')
            self.assertEqual(token, 'llm')
            raw = await self.client.post(base+'llm')
            self.assertEqual((await self.client.post(base+'decision', content=raw.text)).text, 'chat')
            reply = (await self.client.post(base+'reply')).text
            self.assertEqual(reply, '模型暂时不可用，请稍后重试。')
            self.assertNotIn('private-url', raw.text + reply)

    async def test_model_gateway_errors_are_readable(self):
        base = f'/api/dify/{self.room}/{uuid4()}/'
        with patch.object(dialog, 'KEY', 'fake'), \
             patch.object(dialog, 'complete', AsyncMock(side_effect=RuntimeError('secret upstream detail'))):
            self.assertEqual((await self.client.post(base+'prepare', content='画一只小鸟')).text, 'llm')
            raw = (await self.client.post(base+'llm', content='画一只小鸟')).raise_for_status()
            self.assertIn('error', raw.json())
            self.assertNotIn('secret upstream detail', raw.text)
            self.assertEqual((await self.client.post(base+'decision', content=raw.text)).text, 'chat')
            reply = (await self.client.post(base+'reply')).text
            self.assertIn('暂时不可用', reply)
            self.assertNotIn('secret upstream detail', reply)
            self.assertEqual((await self.client.post(base+'control')).status_code,409)

    async def test_invalid_model_decisions_cannot_move_robot(self):
        bad_messages = [
            {'tool_calls': [None]},
            {'tool_calls': [{'function': None}]},
            {'tool_calls': [{'function': {'name': 'invalid', 'arguments': '{}'}}]},
            {'tool_calls': [{'function': {'name': 'draw_control', 'arguments': '{"action":"hack"}'}}]},
            {'tool_calls': [{'function': {'name': 'draw_control', 'arguments': '{"action":"pause","extra":1}'}}]},
            {'tool_calls': [{'function': {'name': 'start', 'arguments': '{bad'}}]},
            {'tool_calls': [{'function': {'name': 'sketch', 'arguments': json.dumps(
                {'title': '圆', 'shapes': [[90,90,30],[90,90,30]]})}}]},
            {'tool_calls': [{'function': {'name': 'sketch', 'arguments': json.dumps(
                {'title': '月亮', 'shapes': [[20,20,90]]})}}]},
            {'tool_calls': [
                {'function': {'name': 'state', 'arguments': '{}'}},
                {'function': {'name': 'redraw', 'arguments': '{}'}}]},
        ]
        for index, message in enumerate(bad_messages):
            base = f'/api/dify/{self.room}/{uuid4()}/'
            with patch.object(dialog, 'KEY', 'fake'), \
                 patch.object(dialog, 'complete', AsyncMock(return_value=message)):
                await self.client.post(base+'prepare', content=f'请画月亮 {index}')
                raw = await self.client.post(base+'llm', content=f'请画月亮 {index}')
                result = await self.client.post(base+'decision', content=raw.text)
                self.assertEqual(result.status_code,200)
                self.assertEqual(result.text, 'chat')
                self.assertEqual((await self.client.post(base+'image')).status_code,409)
                self.assertEqual((await self.client.post(base+'control')).status_code,409)
                reply = (await self.client.post(base+'reply')).text
                self.assertTrue(reply)
                self.assertLessEqual(len(reply), 120)
                for leaked in ('validation error', 'input_value', 'Traceback', 'pydantic'):
                    self.assertNotIn(leaked, reply)
                self.assertNotIn('points', reply)

    async def test_skill_tools_load_on_demand_and_calls_are_shown(self):
        # First turn: only the skill index is visible; agent.yaml tools are not loaded.
        base, token, decision = await self.run_turn('合作画')
        self.assertEqual((token, decision), ('control', 'control'))
        badge = (await self.client.post(base+'call')).text
        self.assertIn('调用技能', badge)
        self.assertIn('use_skill', badge)
        self.assertIn('按需加载', badge)
        control = await self.client.post(base+'control')
        self.assertIn('已按需加载', control.text)
        self.assertIn('SKILL.md', control.text)
        self.assertIn('coop_next', control.text)

        run, token, decision = await self.run_turn('下一步')
        self.assertEqual((token, decision), ('control', 'control'))
        badge = (await self.client.post(run+'call')).text
        self.assertIn('coop_next', badge)
        self.assertIn('专属', badge)
        self.assertIn('你接手', (await self.client.post(run+'control')).text)

        run, token, decision = await self.run_turn('退出合作')
        self.assertEqual((token, decision), ('control', 'control'))
        self.assertIn('退出', (await self.client.post(run+'call')).text)
        await self.client.post(run+'control')

        base = f'/api/dify/{self.room}/{uuid4()}/'
        complete = AsyncMock(return_value={'content': '你好呀'})
        with patch.object(dialog, 'KEY', 'fake'), patch.object(dialog, 'complete', complete):
            idle = await self.client.post(base+'prepare', content='你好')
            self.assertEqual(idle.text, 'llm')
            raw = await self.client.post(base+'llm', content='你好')
            system = complete.await_args.kwargs['messages'][0]['content']
            self.assertNotIn('## 步骤', system)
            self.assertNotIn('coop_next', system)
            names = [t['function']['name'] for t in complete.await_args.kwargs['tools']]
            self.assertEqual(names, ['draw_control','state','redraw','sketch','use_skill'])
            self.assertEqual((await self.client.post(base+'decision', content=raw.text)).text, 'chat')
            self.assertEqual((await self.client.post(base+'call')).text, '')
            self.assertEqual((await self.client.post(base+'reply')).text, '你好呀')

    async def test_prompt_cache_skips_model_on_second_request(self):
        message = {'tool_calls': [{'function': {
            'name': 'sketch',
            'arguments': json.dumps({'title': '围巾小猫',
                'shapes': [[70,130,62,38,133,84,227,84,298,38,290,130,304,177,268,216,222,230,138,230,92,216,56,177,70,130],
                           [129,141,11],[231,141,11],[155,193,170,192,180,182,190,192,205,193]]})}}]}
        complete = AsyncMock(return_value=message)
        query = '画一只戴围巾的小猫'
        with patch.object(dialog, 'KEY', 'fake'), patch.object(dialog, 'complete', complete):
            first = f'/api/dify/{self.room}/{uuid4()}/'
            self.assertEqual((await self.client.post(first+'prepare', content=query)).text, 'llm')
            raw = await self.client.post(first+'llm', content=query)
            self.assertEqual((await self.client.post(first+'decision', content=raw.text)).text, 'sketch')

            second = f'/api/dify/{self.room}/{uuid4()}/'
            self.assertEqual((await self.client.post(second+'prepare', content=query)).text, 'sketch')
            self.assertIn('缓存', (await self.client.post(second+'call')).text)
            self.assertEqual((await self.client.post(second+'llm', content=query)).status_code, 409)
            self.assertEqual(complete.await_count, 1)
            self.assertEqual((await self.client.post(second+'image')).status_code, 200)

    async def test_chat_reply_and_empty_call_badge(self):
        base = f'/api/dify/{self.room}/{uuid4()}/'
        with patch.object(dialog, 'KEY', 'fake'), \
             patch.object(dialog, 'complete', AsyncMock(return_value={'content':'你好呀'})):
            await self.client.post(base+'prepare', content='你好')
            raw = await self.client.post(base+'llm', content='你好')
            self.assertEqual((await self.client.post(base+'decision', content=raw.text)).text, 'chat')
            self.assertEqual((await self.client.post(base+'call')).text, '')
            self.assertEqual((await self.client.post(base+'reply')).text, '你好呀')

    async def test_offline_dify_matches_standalone(self):
        with patch.object(dialog, 'KEY', ''), \
             patch.object(dialog, '_url', return_value='https://example.invalid/chat'):
            base, token, decision = await self.run_turn('画小猫')
            self.assertEqual((token, decision), ('sketch', 'sketch'))
            self.assertIn('本地离线示例', (await self.client.post(base+'call')).text)
            self.assertEqual((await self.client.post(base+'llm', content='画小猫')).status_code, 409)
            self.assertEqual((await self.client.post(base+'image')).status_code, 200)

    async def test_rejected_example_while_drawing_has_no_sketch_badge(self):
        fake = AsyncMock(return_value={'trace':[
            dict(group=1, part='头部', ms=[0, 500], points=[[10,20],[20,20]])]})
        with patch.object(main.cache, 'infer', fake), patch.object(dialog, 'KEY', ''):
            base, _, _ = await self.run_turn('示例小猫')
            png = await self.client.post(base+'image')
            plan = await self.client.post('/api/plan?include_trace=false',
                                          content=png.content, headers={'Content-Type':'image/png'})
            await self.client.post(base+'load', json=plan.json())
            run, token, decision = await self.run_turn('开始画')
            self.assertEqual((token, decision), ('control', 'control'))
            await self.client.post(run+'control')
            run, token, decision = await self.run_turn('示例小猫')
            self.assertEqual((token, decision), ('chat', 'chat'))
            self.assertEqual((await self.client.post(run+'call')).text, '')
            self.assertIn('先取消', (await self.client.post(run+'reply')).text)
            self.assertEqual((await self.client.post(run+'image')).status_code, 409)

    async def test_one_shot_skill_tool_badge_for_local_pause(self):
        with patch.object(dialog, 'KEY', ''):
            base, token, decision = await self.run_turn('一次画完')
            self.assertEqual((token, decision), ('control', 'control'))
            self.assertIn('use_skill', (await self.client.post(base+'call')).text)
            self.assertIn('一次画完', (await self.client.post(base+'control')).text)
            run, token, decision = await self.run_turn('暂停')
            self.assertEqual((token, decision), ('control', 'control'))
            badge = (await self.client.post(run+'call')).text
            self.assertIn('pause_drawing', badge)
            self.assertIn('专属', badge)
            self.assertIn('暂停', (await self.client.post(run+'control')).text)

    async def test_board_thinking_reset_between_turns(self):
        board = Board(main.cache, main.prompt_cache)
        self.addAsyncCleanup(board.session.close)
        with patch.object(dialog, 'KEY', 'fake'):
            self.assertEqual(board.prepare(str(uuid4()), '你好'), 'llm')
            self.assertTrue(board.session.thinking)
            self.assertEqual(board.prepare(str(uuid4()), '暂停'), 'control')
            self.assertFalse(board.session.thinking)

    async def test_stale_llm_cannot_override_new_turn(self):
        started = asyncio.Event()
        release = asyncio.Event()
        async def slow(messages, **kwargs):
            started.set()
            await release.wait()
            return {'content': '旧回复'}
        run1 = f'/api/dify/{self.room}/{uuid4()}/'
        with patch.object(dialog, 'KEY', 'fake'), patch.object(dialog, 'complete', slow):
            self.assertEqual((await self.client.post(run1+'prepare', content='你好')).text, 'llm')
            task = asyncio.create_task(self.client.post(run1+'llm', content='你好'))
            await asyncio.wait_for(started.wait(), 1)
            run2 = f'/api/dify/{self.room}/{uuid4()}/'
            self.assertEqual((await self.client.post(run2+'prepare', content='暂停')).text, 'control')
            release.set()
            result = await task
            self.assertEqual(result.json(), {'error': 'stale'})
            self.assertEqual((await self.client.post(run2+'decision', content='control')).text, 'control')
            self.assertIn('draw_control(action=pause)',
                          (await self.client.post(run2+'call')).text)

    async def test_studio_plan_and_memory(self):
        from memory.wiki import Wiki
        with TemporaryDirectory() as root, patch.object(main.config.memory, 'enabled', True), \
             patch('providers.dify.Wiki', side_effect=lambda identity: Wiki(identity, Path(root))), \
             patch.object(main.cache, 'infer', AsyncMock(return_value={'trace': [
                 dict(group=1, part='猫头', ms=[0, 10], points=[[1, 1], [2, 2]])]})):
            base, _, _ = await self.run_turn('示例小猫')
            plan = (await self.client.post(base+'plan')).raise_for_status().json()
            self.assertEqual(set(plan), {'plan_id', 'cache'})
            loaded = await self.client.post(base+'load?with_link=true', json=plan)
            self.assertIn('?dify='+self.room, loaded.text)
            base, _, _ = await self.run_turn('画一笔')
            await self.client.post(base+'control')
            async with asyncio.timeout(3):
                while not list(Path(root).glob('*/index.md')):
                    await asyncio.sleep(.02)
            base, token, decision = await self.run_turn('上次画了什么？')
            self.assertEqual((token, decision), ('memory', 'memory'))
            answer = (await self.client.post(base+'memory')).text
            self.assertIn('小猫', answer)
            self.assertNotIn('.md', answer)
            self.room = str(uuid4())
            base, _, _ = await self.run_turn('上次画了什么？')
            self.assertNotIn('小猫', (await self.client.post(base+'memory')).text)

    async def test_model_receipt_binding(self):
        with patch.object(dialog, 'KEY', 'fake'), patch.object(dialog, 'complete',
                AsyncMock(return_value=dict(content='你好', reasoning_content='internal'))):
            base, _, _ = await self.run_turn('你好啊')
            self.assertNotIn('internal', (await self.client.post(base+'llm')).text)
            forged = {'tool_calls':[{'function':dict(name='start',arguments='{}')}]}
            self.assertEqual((await self.client.post(base+'decision', json=forged)).text, 'chat')
            self.assertEqual((await self.client.post(base+'control')).status_code, 409)

    async def test_failed_plan_no_board_link(self):
        with patch.object(main.cache, 'infer', AsyncMock(side_effect=ConnectionRefusedError)):
            base, _, _ = await self.run_turn('示例小猫')
            plan = (await self.client.post(base+'plan')).json()
            answer = await self.client.post(base+'load?with_link=true', json=plan)
            self.assertNotIn('?dify=', answer.text)
            self.assertIn('无法规划', answer.text)

    async def test_review_nodes_share_checkpoint_and_do_not_move_pen(self):
        base, _, _ = await self.run_turn('开始画')
        await self.client.post(base+'control')
        frame = await self.client.post(base+'capture')
        self.assertEqual(frame.headers['content-type'], 'image/png')
        self.assertIn('画至组末', (await self.client.post(base+'verdict')).text)
        self.assertIn('0 笔', (await self.client.post(base+'timeline')).text)
        next_base, _, _ = await self.run_turn('暂停')
        self.assertEqual((await self.client.post(base+'verdict')).status_code, 409)
        self.assertIn('已暂停', (await self.client.post(next_base+'control')).text)
