import asyncio
from copy import deepcopy
from uuid import uuid4

from capabilities.drawing.inksteps import sample, sample_png
from capabilities.drawing.sketch import Sketch
from robot_tools.player import Simulator
from robot_tools.backend import Backend, validate_trace
from robot_tools.status import snapshot as read_snapshot
from robot_tools.status_query import StatusQuery
from providers import dialog, skills
from core.visual_run import VisualRun
from memory.wiki import is_recall
from settings import config

STATES = dict(ready='待开始',drawing='绘制中',paused='已暂停',cancelled='已取消',completed='已完成')


class Agent:
    def __init__(self, *, wiki=None, backend_factory=None, hand_input=False):
        self.hand_input = hand_input
        if backend_factory is None:
            backend_factory = Simulator
            if config.robot.backend == 'mujoco':
                from hardware.mujoco.backend import Piper
                backend_factory = Piper
            elif config.robot.backend == 'piper_sdk_sim':
                from hardware.piper_sdk.backend import SdkPiper
                backend_factory = SdkPiper
            elif config.robot.backend == 'ros2':
                from hardware.ros2.backend import Ros2Piper
                backend_factory = Ros2Piper
        self.wiki = wiki
        self.backend_factory = backend_factory
        self.sim: Backend
        self.rev = 0
        self.skill = None
        self.skill_offset = 0
        self.skill_teaching = False
        self.target = None
        self.redraw_pending = False
        self.outline = []
        self.load(sample(), '圆窗小屋', target=sample_png())

    @staticmethod
    def build_outline(strokes):
        """LLM 可见的轻量语义大纲：只有分组、部件、讲解和笔数，不含坐标/时间。"""
        outline = []
        for stroke in strokes:
            group = stroke.get('group')
            if not outline or outline[-1]['group'] != group:
                outline.append(dict(group=group, label='', text='', stroke_count=0))
            item = outline[-1]
            item['stroke_count'] += 1
            if not item['label']:
                item['label'] = stroke.get('label') or stroke.get('part') or ''
            if not item['text']:
                item['text'] = stroke.get('text') or ''
        return outline

    def load(self, strokes, name, *, keep_session=False, target=None, task_id=None):
        previous = getattr(self, "sim", None)
        restore = self.skill_teaching if self.skill else None
        validate_trace(strokes)
        sim = self.backend_factory(strokes)
        if previous is not None and hasattr(previous, 'close'):
            previous.close()
        outline = self.build_outline(strokes)
        self.visual = None
        self.sim = sim
        self.sim.speed = previous.speed if previous else config.robot.speed
        self.sim.teaching = (restore if restore is not None
                             else previous.teaching if previous else config.robot.teaching)
        self.skill = None
        self.skill_offset = 0
        self.skill_teaching = False
        self.target = target
        self.redraw_pending = False
        self.planning = None
        self.planning_id = None
        self.name = name
        self.task_id = task_id or uuid4().hex
        self.outline = outline
        if not keep_session:
            self.history = []
        self.rev += 1

    def groups_done(self):
        s = self.sim
        return sum(1 for i in range(s.index)
                   if i+1 == len(s.strokes) or s.strokes[i]['group'] != s.strokes[i+1]['group'])

    def total_groups(self):
        strokes = self.sim.strokes
        return sum(1 for i in range(len(strokes))
                   if i+1 == len(strokes) or strokes[i]['group'] != strokes[i+1]['group'])

    @property
    def hand_coop(self):
        return self.hand_input and self.skill is not None and self.skill.name == 'coop'

    def turn(self):
        if self.hand_coop:
            if self.sim.state in ('completed', 'cancelled') or self.sim.index == len(self.sim.strokes):
                return None
            return '你' if self.visual and self.visual.waiting_hand else '小墨'
        if not self.skill or not self.skill.turns:
            return None
        done = 0 if self.sim.state in ('ready', 'cancelled') else self.groups_done()
        return self.skill.turns[(done + self.skill_offset) % len(self.skill.turns)]

    def next_part(self):
        s = self.sim
        if s.state in ('ready', 'cancelled'):
            return s.strokes[0]['part']
        if s.index < len(s.strokes):
            return s.strokes[s.index]['part']
        return ''

    def snapshot(self, index=None):
        s = self.sim
        if index is None:
            index = s.index
        current = s.strokes[min(index, len(s.strokes)-1)]
        return dict(task_id=self.planning_id or self.task_id, title=self.name, planning=self.planning,
                    state=s.state if index == s.index else 'drawing',
                    index=index, elapsed=round(s.elapsed) if index == s.index else 0,
                    speed=s.speed, teaching=s.teaching, total=len(s.strokes),
                    group_id=current['group'], part=current['part'],
                    completed_part=self.completed_part(index),
                    outline=[dict(item) for item in self.outline],
                    skill=self.skill.name if self.skill else None,
                    skill_title=self.skill.title if self.skill else None,
                    visual=self.visual.report() if self.visual else None, turn=self.turn())

    def status(self, *, include_image=False, include_robot=False, include_plan=False):
        return read_snapshot(self, include_image=include_image, include_robot=include_robot,
                             include_plan=include_plan)

    def completed_part(self, index):
        s = self.sim
        for i in range(index - 1, -1, -1):
            if i+1 == len(s.strokes) or s.strokes[i]['group'] != s.strokes[i+1]['group']:
                return s.strokes[i]['part']

    def advance(self, ms):
        s = self.sim
        index = s.index
        events = s.advance(ms)
        if self.visual and self.visual.phase == 'drawing' and s.state == 'paused':
            if getattr(s, 'fault', ''):
                self.visual.phase = 'paused'
                self.visual.reason = self.visual.observation = '仿真停止，请取消后重新开始。' + s.fault
                return
            self.visual.boundary = True
            self.visual.phase = 'checking'
        yield from self.stroke_events(index, events)

    def stroke_events(self, index, events):
        s = self.sim
        for event in events:
            if event == 'stroke_completed':
                index += 1
            stroke = s.strokes[index-1]
            report = self.snapshot(index)
            report.update(type=event, stroke_id=index, group_id=stroke['group'],
                          part=stroke['part'])
            yield report

    async def feedback(self):
        s = self.sim
        report = self.snapshot()
        if (s.state == 'paused' and s.index and
                s.strokes[s.index-1]['group'] == s.strokes[s.index]['group']):
            return f'第 {s.index} 笔画好了，说“下一笔”再画一笔。'
        if self.skill and (self.skill.feedback or self.skill.completed):
            template = self.skill.completed if s.state == 'completed' else self.skill.feedback
            if template:
                fields = dict(report, next_turn=report.get('turn') or '',
                              next_part=self.next_part(), groups=self.total_groups())
                try:
                    return template.format(**fields)
                except (KeyError, ValueError):
                    pass
        if s.state == 'completed':
            fallback = f'画好啦！一共画了 {s.index} 笔。'
        elif s.state == 'paused':
            fallback = f'{report["completed_part"]}画好了，说“继续”开始下一步。'
        else:
            fallback = s.strokes[s.index].get('text') or f'接下来画{report["part"]}。'
        if config.model.progress_feedback and dialog.available():
            try:
                return await dialog.narrate(dict(report, hint=fallback)) or fallback
            except Exception:
                pass
        return fallback

    def plan(self):
        return dict(type='plan',name=self.name, voice=config.voice.model_dump(), strokes=self.sim.strokes,
                    provider=dialog.MODEL if dialog.available() else '本地指令',**self.snapshot())

    def exit_skill(self):
        if not self.skill:
            return None
        title = self.skill.title
        if self.hand_coop and self.visual:
            self.visual.coop = self.visual.waiting_hand = False
        self.skill = None
        self.skill_offset = 0
        self.sim.teaching = self.skill_teaching
        self.skill_teaching = False
        return title

    def switch_skill(self, name):
        if name in ('off', 'exit', 'none', ''):
            if self.hand_coop and self.visual and self.visual.phase in ('checking', 'drawing'):
                self.visual.command('pause')
            title = self.exit_skill()
            return f'已退出「{title}」。' if title else '当前没有启用技能包。'
        target = skills.get(name) or skills.by_name(name)
        if not target:
            return '没有这个技能包。'
        if self.planning:
            return f'InkSteps 正在规划「{self.planning}」，请稍等。'
        try:
            target.load()
        except Exception:
            return f'技能包「{target.title}」加载失败。'
        if self.hand_input and target.name == 'coop' and self.sim.state in ('drawing', 'paused'):
            return '已在合作画中。' if self.hand_coop else '请先取消当前绘画，再开始一人一笔。'
        self.exit_skill()
        self.skill_teaching = self.sim.teaching
        self.skill = target
        self.skill_offset = 0
        s = self.sim
        if self.hand_coop:
            s.teaching = False
            return '已进入「合作画」。小墨先画一笔，轮到你时在画板上拖动，松手换人。' + self.command('start')
        s.teaching = target.pause_at == 'group'
        started = False
        before = s.state
        if target.auto_start and before in ('ready', 'paused', 'cancelled'):
            self.command('start')
            started = True
        answer = f'已进入「{target.title}」：{target.description}'
        if target.loaded:
            tools = '、'.join(tool.name for tool in target.tools) or '无'
            answer += (f'\n🧩 已按需加载技能「{target.title}」（{target.name}）：'
                       f'SKILL.md 正文、agent.yaml；专属工具：{tools}')
        if started:
            answer += '正在核对画板，随时说“暂停”或“继续”。'
        elif target.turns:
            if s.state == 'completed':
                answer += '当前画稿已画完，说“重新画”可以重新规划。'
            else:
                answer += f'现在轮到{self.turn()}，说“下一步”继续。'
        elif s.state == 'completed':
            answer += '当前画稿已画完，说“重新画”可以重新规划。'
        return answer

    def redraw(self):
        if self.planning:
            return f'InkSteps 正在规划「{self.planning}」，请稍等。'
        if not self.target:
            return '没有可重新规划的画稿，请先上传或描述要画的内容。'
        previous = self.sim
        self.visual = None
        self.exit_skill()
        previous.control('cancel')
        self.sim = self.backend_factory(previous.strokes)
        if hasattr(previous, 'close'):
            previous.close()
        self.skill = None
        self.skill_offset = 0
        self.skill_teaching = False
        self.history = []
        self.task_id = uuid4().hex
        self.planning = None
        self.planning_id = None
        self.redraw_pending = True
        return '已清理之前的进度和技能状态，正在重新规划当前画稿。'

    def skill_command(self, tool):
        s = self.sim
        action = tool.action
        if action in dialog.TOOLS:
            return self.command(action)
        if self.planning:
            return f'InkSteps 正在规划「{self.planning}」，请稍等。'
        if self.hand_coop:
            if s.state in ('completed', 'cancelled'):
                return '本轮已结束，点击“重新画”从头开始。'
            if action == 'swap':
                if not self.visual.waiting_hand:
                    return '请等小墨画完这一笔再换人。'
                return self.visual.command('swap')
            return self.visual.command('resume')
        if action == 'next':
            if s.state == 'completed':
                return '这幅画已经画完了，说“重画”可以再来一次。'
            if s.state == 'drawing':
                return '正在画这一组，画完就换人。'
            actor, part = self.turn() or '你', self.next_part()
            self.command('step')
            return f'{actor}接手，开始画{part}。'
        if action == 'swap':
            if s.state == 'drawing':
                return '正在画这一组，画完再换人。'
            if not self.skill.turns:
                return '当前技能包不支持换人。'
            self.skill_offset += 1
            actor = self.turn()
            if s.state == 'completed':
                return f'已画完，下一轮由{actor}开始。'
            return f'换人：下一组由{actor}接手，画{self.next_part()}。'
        return '这个技能动作暂时不可用。'

    def start(self, *, task_id):
        return self.motion_tool('start', task_id)

    def cancel(self, *, task_id):
        return self.motion_tool('cancel', task_id)

    def pause(self, *, task_id):
        return self.motion_tool('pause', task_id)

    def resume(self, *, task_id, checkpoint_id=None):
        return self.motion_tool('resume', task_id, checkpoint_id)

    def motion_tool(self, action, task_id, checkpoint_id=None):
        run, sim = self.visual, self.sim

        active_id = self.planning_id or self.task_id

        def result(accepted, message):
            current = self.visual
            if self.planning:
                return dict(accepted=accepted, message=message, task_id=active_id, state='preparing',
                            phase='preparing', checkpoint=None)
            return dict(accepted=accepted, message=message, task_id=active_id, state=sim.state,
                        phase=current.phase if current else sim.state,
                        checkpoint=deepcopy(current.breakpoint) if current else None)

        if action not in ('start', 'cancel', 'pause', 'resume'):
            return result(False, '未知绘画动作。')
        if task_id != active_id:
            return result(False, '画稿已更换，指令已失效。')
        if self.planning:
            if action != 'cancel':
                return result(False, f'InkSteps 正在规划「{self.planning}」，请稍等。')
            self.rev += 1
            self.planning = self.planning_id = None
            return dict(accepted=True, task_id=active_id, state='cancelled', phase='cancelled',
                        checkpoint=None, message='已取消规划，保留原画稿。')
        if action == 'start':
            if sim.state != 'ready' or run or not isinstance(sim, Simulator):
                return result(False, '仅可启动待开始的画稿。暂停后请使用继续。')
            if getattr(sim, 'fault', ''):
                return result(False, '仿真故障，请先检查。')
            return result(True, self.command('start'))
        if action == 'cancel':
            if sim.state == 'completed':
                return result(False, '绘画已经完成。')
            self.rev += 1
            if sim.state == 'cancelled':
                return result(True, '绘画已取消。')
            if run:
                return result(True, run.command('cancel'))
            sim.control('cancel')
            return result(sim.state == 'cancelled', '已取消待开始的画稿。' if sim.state == 'cancelled'
                          else '执行器未确认取消。')
        if not run or run.phase in ('verified', 'cancelled'):
            return result(False, f'当前{STATES[sim.state]}，没有可操作的绘画。')
        if getattr(sim, 'fault', ''):
            return result(False, '仿真故障，请先取消。' + sim.fault)
        if action == 'resume':
            if run.waiting_hand:
                return result(False, '轮到你画一笔了，或说“换人”让小墨代画。')
            if run.phase != 'paused' or not run.position_matches():
                return result(False, '没有可恢复的已确认断点。')
            if checkpoint_id is not None and checkpoint_id != run.breakpoint['checkpoint_id']:
                return result(False, '断点已更新，旧继续指令已失效。')
        self.rev += 1
        if action == 'pause' and run.phase == 'paused':
            return result(True, '已暂停，保留当前断点。')
        return result(True, run.command(action))

    def command(self, action):
        if action in ('pause', 'resume', 'cancel', 'stop'):
            return self.motion_tool('cancel' if action == 'stop' else action,
                                     self.planning_id or self.task_id)['message']
        self.rev += 1
        if action.startswith('skill:'):
            return self.switch_skill(action[6:])
        if self.skill and self.skill.has_tool(action):
            return self.skill_command(self.skill.tool(action))
        if action == 'redraw':
            return self.redraw()
        action = {'stop': 'cancel', 'state': 'status', 'draw_all': 'finish'}.get(action, action)
        if action == 'visual':
            action = 'start'
        s = self.sim
        if self.planning:
            if action in ('status', 'start', 'resume', 'step', 'stroke', 'finish'):
                return f'InkSteps 正在规划「{self.planning}」，请稍等。'
        if action in ('finish', 'auto') and self.skill:
            self.exit_skill()
        active = self.visual and self.visual.phase not in ('verified', 'cancelled')
        if action in ('slower', 'faster'):
            s.control(action)
            return f'画笔速度已调到 {s.speed:g} 倍。'
        if action == 'teach':
            s.teaching = True
            return '每画完一组并核对后，我会停下来等你。'
        if action in ('auto', 'finish'):
            s.teaching = False
        if action == 'step':
            s.teaching = True
        if active:
            if action in ('start', 'step', 'stroke', 'finish', 'auto'):
                return self.visual.command(action)
            if self.visual.phase == 'checking':
                return f'正在核对画板截图，可随时暂停。已画 {s.index}/{len(s.strokes)} 笔。'
            if self.visual.phase == 'paused' and self.visual.reason:
                return f'已暂停，已画 {s.index}/{len(s.strokes)} 笔。{self.visual.reason}'
        elif action in ('start', 'step', 'stroke', 'finish'):
            if action == 'finish' and s.state == 'completed':
                return '已经全部画完了。'
            if not isinstance(s, Simulator):
                return '当前执行器未提供画板截图，不能开始绘制。'
            if s.state != 'ready':
                self.task_id = uuid4().hex
            self.visual = VisualRun(s, coop=self.hand_coop)
            self.visual.single = action == 'stroke'
            return '正在检查起始画板，核对后开始绘画。'
        elif action == 'auto':
            return '已切换为连续视觉绘画。'
        part = ''
        if s.state not in ('completed','cancelled') and s.index < len(s.strokes):
            current = s.strokes[s.index]['part']
            if (s.state == 'paused' and s.index and not s.elapsed
                    and s.strokes[s.index-1]['group'] != s.strokes[s.index]['group']):
                part = f'刚画完{self.completed_part(s.index)}，下一步画{current}，'
            else:
                part = f'当前部件是{current}，'
        turn = f'「{self.skill.title}」轮到{self.turn()}，' if self.skill and self.turn() else ''
        return f'{STATES[s.state]}，{turn}{part}已画 {s.index}/{len(s.strokes)} 笔。'

    def apply_reply(self, rev, action, text):
        if rev != self.rev:
            return None
        if isinstance(text, StatusQuery):
            return text
        return self.command(action) if action else text

    async def talk(self, text, *, prompt_cache=None):
        self.rev += 1
        rev = self.rev
        if self.wiki and is_recall(text):
            answer = await asyncio.to_thread(self.wiki.recent_answer)
            return answer if self.rev == rev else None
        result = dialog.fastpath(text, self.skill, visual=bool(self.visual))
        skill_name = self.skill.name if self.skill else None
        if self.wiki:
            prompt_cache = None
        if result is None and prompt_cache is not None:
            try:
                result = prompt_cache.get(text, dialog.MODEL, skill=skill_name)
            except Exception:
                result = None
        if result is not None:
            answer = result if isinstance(result, (Sketch, StatusQuery)) else self.command(result)
        else:
            try:
                action, reply = await dialog.chat(text, self.snapshot(), self.history, skill=self.skill, wiki=self.wiki)
                if isinstance(reply, Sketch) and prompt_cache is not None and dialog.available():
                    try:
                        prompt_cache.put(text, dialog.MODEL, reply, skill=skill_name)
                    except Exception:
                        pass
                answer = self.apply_reply(rev,action,reply)
            except Exception:
                answer = dialog.MODEL_UNAVAILABLE if rev == self.rev else None
        if answer and not isinstance(answer, (Sketch, StatusQuery)):
            self.remember(text, answer)
        return answer

    def remember(self, text, answer):
        self.history = (self.history + [dict(role='user',content=text),dict(role='assistant',content=answer)])[-8:]
