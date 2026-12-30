import json
import tempfile
import unittest
from visual_fixture import approve, complete as finish_visual
from pathlib import Path
from unittest.mock import patch

from core.agent import Agent
from providers import dialog, skills


class SkillPackTests(unittest.IsolatedAsyncioTestCase):
    def test_anthropic_skill_and_minimal_toolkit(self):
        pack = skills.get('coop')
        self.assertEqual(pack.name, 'coop')
        self.assertEqual(pack.title, '合作画')
        self.assertTrue((pack.root/'SKILL.md').is_file())
        self.assertIn('## 步骤', pack.body)
        self.assertEqual(pack.triggers[0], '合作画')
        self.assertEqual(pack.exits[0], '退出合作')
        self.assertTrue(pack.has_tool('coop_next'))
        payload = dialog.intent_payload('你好', {}, [])
        names = [t['function']['name'] for t in payload['tools']]
        self.assertEqual(names, ['draw_control', 'state', 'redraw', 'sketch', 'use_skill'])
        draw = payload['tools'][0]['function']
        self.assertIn('draw_all', draw['parameters']['properties']['action']['enum'])
        self.assertIn('sketch', names)
        self.assertIn('use_skill', names)
        self.assertNotIn('coop_next', names)
        self.assertNotIn('slower', names)
        self.assertNotIn('start', names)
        self.assertNotIn('finish', names)
        system = payload['messages'][0]['content']
        self.assertIn('coop（合作画）', system)
        self.assertNotIn('## 步骤', system)
        with self.assertRaises(ValueError):
            dialog.decode({'tool_calls': [{'function': {'name': 'coop_next', 'arguments': '{}'}}]})

    def test_allowed_tools_keeps_use_skill_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/'limited'
            root.mkdir()
            (root/'SKILL.md').write_text(
                '---\nname: limited\ndescription: 限制工具的示例技能。\n'
                'allowed-tools: limited_tool\n---\n# Limited\n正文\n')
            (root/'agent.yaml').write_text(
                'tools:\n  - name: limited_tool\n    description: 示例\n    action: next\n')
            pack = skills.load(tmp)['limited']
            payload = dialog.intent_payload('你好', {}, [], skill=pack)
            names = [tool['function']['name'] for tool in payload['tools']]
            self.assertIn('limited_tool', names)
            self.assertIn('use_skill', names)
            self.assertNotIn('sketch', names)
            self.assertIn('allowed-tools', payload['messages'][0]['content'])
            self.assertEqual(
                dialog.decode({'tool_calls': [{'function': {
                    'name': 'limited_tool', 'arguments': '{}'}}]}, pack),
                ('limited_tool', ''))
            self.assertEqual(dialog.valid_action('limited_tool', pack), True)
            self.assertEqual(dialog.valid_action('skill:off', pack), True)
            self.assertEqual(dialog.valid_action('redraw', pack), False)
            for name, args in [('sketch', json.dumps({'title': '圆', 'shapes': [[50,50,20]]})),
                               ('draw_control', '{"action":"pause"}'),
                               ('redraw', '{}')]:
                with self.assertRaises(ValueError):
                    dialog.decode({'tool_calls': [{'function': {
                        'name': name, 'arguments': args}}]}, pack)

    def test_skill_md_validation_and_default_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/'demo'
            root.mkdir()
            (root/'SKILL.md').write_text(
                '---\nname: demo\ndescription: 一个最小示例技能。\n---\n# Demo\n内容\n')
            loaded = skills.load(tmp)
            pack = loaded['demo']
            self.assertEqual(pack.title, 'demo')
            self.assertFalse(pack.loaded)
            self.assertEqual(pack.runtime().pause_at, 'none')
            self.assertEqual(pack.runtime().tools, [])
            self.assertFalse(pack.loaded)
            pack.load()
            self.assertTrue(pack.loaded)
            self.assertIn('# Demo', pack.body)
            (root/'SKILL.md').write_text('没有 frontmatter')
            with self.assertRaises(ValueError):
                skills.load(tmp)

    async def test_coop_turns_feedback_and_exit(self):
        a = Agent()
        with patch.object(dialog, 'KEY', ''):
            answer = await a.talk('合作画')
            self.assertIn('合作画', answer)
            self.assertEqual(a.skill.name, 'coop')
            self.assertTrue(a.sim.teaching)
            self.assertEqual(a.turn(), '你')
            self.assertEqual(a.snapshot()['skill'], 'coop')
            self.assertIsNone(dialog.local('下一步', None))
            self.assertEqual(dialog.local('下一步', a.skill), 'coop_next')

            payload = dialog.intent_payload('下一步', a.snapshot(), a.history, skill=a.skill)
            names = [t['function']['name'] for t in payload['tools']]
            self.assertIn('coop_next', names)
            self.assertIn('coop_swap', names)
            system = payload['messages'][0]['content']
            self.assertIn('【当前技能包：合作画（coop）】', system)
            self.assertIn('## 步骤', system)
            # Inactive skills stay an index; only the enabled skill body and tools are loaded.
            idle = dialog.intent_payload('你好', a.snapshot(), a.history)
            idle_tools = [tool['function']['name'] for tool in idle['tools']]
            idle = idle['messages'][0]['content']
            self.assertIn('合作画', idle)
            self.assertNotIn('## 步骤', idle)
            self.assertNotIn('coop_next', idle_tools)
            active = dialog.intent_payload('下一步', a.snapshot(), a.history, skill=a.skill)
            active_tools = [tool['function']['name'] for tool in active['tools']]
            active = active['messages'][0]['content']
            self.assertIn('## 步骤', active)
            self.assertIn('coop_next', active)
            self.assertIn('coop_next', active_tools)
            self.assertNotIn('pause_drawing', active)

            answer = await a.talk('下一步')
            self.assertIn('你接手', answer)
            approve(a)
            self.assertEqual(a.sim.state, 'drawing')
            events = list(a.advance(100000))
            approve(a)
            self.assertEqual(events[-1]['type'], 'group_completed')
            self.assertEqual(a.sim.state, 'paused')
            self.assertEqual(a.turn(), '小墨')
            feedback = await a.feedback()
            self.assertIn('轮到小墨', feedback)
            self.assertIn('下一步', feedback)

            answer = await a.talk('换人')
            self.assertIn('换人', answer)
            self.assertIn('你', answer)
            self.assertEqual(a.turn(), '你')
            self.assertEqual(a.sim.state, 'paused')

            answer = await a.talk('退出合作')
            self.assertIn('退出', answer)
            self.assertIsNone(a.skill)
            self.assertFalse(a.sim.teaching)

    async def test_use_skill_tool_and_finish_clears_skill(self):
        a = Agent()
        rev = a.rev
        action, reply = dialog.decode({'tool_calls': [{'function': {
            'name': 'use_skill', 'arguments': json.dumps({'name': '合作画'})}}]})
        self.assertEqual((action, reply), ('skill:coop', ''))
        self.assertIn('合作画', a.apply_reply(rev, action, reply))
        self.assertEqual(a.skill.name, 'coop')
        a.command('finish')
        approve(a)
        self.assertIsNone(a.skill)
        self.assertEqual(a.sim.state, 'drawing')
        self.assertFalse(a.sim.teaching)

        off, _ = dialog.decode({'tool_calls': [{'function': {
            'name': 'use_skill', 'arguments': json.dumps({'name': 'off'})}}]})
        self.assertEqual(off, 'skill:off')
        with self.assertRaises(ValueError):
            dialog.decode({'tool_calls': [{'function': {
                'name': 'use_skill', 'arguments': json.dumps({'name': '不存在'})}}]})

    async def test_one_shot_skill_pause_resume_and_redraw_tool(self):
        a = Agent()
        with patch.object(dialog, 'KEY', ''):
            answer = await a.talk('一次画完')
            self.assertIn('一次画完', answer)
            self.assertEqual(a.skill.name, 'one-shot')
            self.assertFalse(a.sim.teaching)
            approve(a)
            self.assertEqual(a.sim.state, 'drawing')

            payload = dialog.intent_payload('暂停', a.snapshot(), a.history, skill=a.skill)
            names = [t['function']['name'] for t in payload['tools']]
            for name in ('pause_drawing', 'resume_drawing', 'redraw', 'draw_control'):
                self.assertIn(name, names)
            system = payload['messages'][0]['content']
            self.assertIn('# 一次画完', system)
            self.assertIn('随时暂停', system)

            list(a.advance(1000))
            self.assertEqual(a.sim.state, 'drawing')
            answer = await a.talk('暂停')
            self.assertIn('暂停', answer)
            self.assertEqual(a.sim.state, 'paused')
            before = (a.sim.index, a.sim.elapsed)
            list(a.advance(1000))
            self.assertEqual((a.sim.index, a.sim.elapsed), before)
            answer = await a.talk('继续')
            approve(a)
            self.assertEqual(a.sim.state, 'drawing')

            action, _ = dialog.decode({'tool_calls': [{'function': {
                'name': 'pause_drawing', 'arguments': '{}'}}]}, a.skill)
            self.assertEqual(action, 'pause_drawing')
            a.command(action)
            self.assertEqual(a.sim.state, 'paused')
            a.command('resume_drawing')
            approve(a)
            self.assertEqual(a.sim.state, 'drawing')
            finish_visual(a)
            self.assertEqual(a.sim.state, 'completed')
            self.assertIn('一次画完啦', await a.feedback())

    async def test_redraw_clears_previous_state(self):
        a = Agent()
        with patch.object(dialog, 'KEY', ''):
            self.assertTrue(a.target)
            a.remember('旧对话', '旧回复')
            await a.talk('一次画完')
            list(a.advance(1000))
            answer = await a.talk('暂停')
            self.assertEqual(a.sim.state, 'paused')
            old_task = a.task_id
            self.assertIsNotNone(a.skill)

            self.assertEqual(dialog.local('重新画', a.skill), 'redraw')
            self.assertEqual(dialog.decode({'tool_calls': [{'function': {
                'name': 'redraw', 'arguments': '{}'}}]}), ('redraw', ''))
            answer = await a.talk('重新画')
            self.assertIn('重新规划', answer)
            self.assertIsNone(a.skill)
            self.assertFalse(a.sim.teaching)
            self.assertEqual((a.sim.state, a.sim.index, a.sim.elapsed), ('ready', 0, 0))
            self.assertNotEqual(a.task_id, old_task)
            self.assertTrue(a.redraw_pending)
            self.assertTrue(a.target)
            self.assertFalse(any(m['content'] == '旧对话' for m in a.history))
