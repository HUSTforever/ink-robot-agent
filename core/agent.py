from uuid import uuid4
from settings import config

from capabilities.drawing.inksteps import sample
from hardware.simulator import Simulator
from providers import dialog

STATES = dict(ready='待开始',drawing='绘制中',paused='已暂停',cancelled='已取消',completed='已完成')


class Agent:
    def __init__(self):
        self.rev = 0
        self.load(sample(), '圆窗小屋')

    def load(self, strokes, name):
        self.sim = Simulator(strokes)
        self.sim.speed = config.robot.speed
        self.sim.teaching = config.robot.teaching
        self.name = name
        self.task_id = uuid4().hex
        self.history = []
        self.rev += 1

    def snapshot(self):
        s = self.sim
        return dict(task_id=self.task_id, state=s.state, index=s.index, elapsed=round(s.elapsed),
                    speed=s.speed, teaching=s.teaching, total=len(s.strokes),
                    part=s.strokes[min(s.index,len(s.strokes)-1)]['part'])

    def plan(self):
        return dict(type='plan',name=self.name, voice=config.voice.model_dump(), strokes=self.sim.strokes,
                    provider=dialog.MODEL if dialog.KEY else '本地指令',**self.snapshot())

    def command(self, action):
        self.rev += 1
        s = self.sim
        before = s.state
        s.control(action)
        if action in ('slower','faster'):
            return f'画笔速度已调到 {s.speed:g} 倍。'
        if action in ('teach','auto'):
            return '每画完一组，我会停下来等你。' if s.teaching else '已切换为连续绘画。'
        if before != s.state:
            if s.state == 'drawing':
                return s.strokes[s.index].get('text') or '好，我们接着画。'
            return '已暂停，准备好了就说“继续”。' if s.state=='paused' else '已取消这次绘画。'
        part = '' if s.state in ('completed','cancelled') else f'当前部件是{s.strokes[s.index]["part"]}，'
        return f'{STATES[s.state]}，{part}已画 {s.index}/{len(s.strokes)} 笔。'

    def apply_reply(self, rev, action, text):
        if rev != self.rev:
            return None
        return self.command(action) if action else text

    async def talk(self, text):
        self.rev += 1
        rev = self.rev
        action = dialog.local(text)
        if action:
            answer = self.command(action)
        else:
            try:
                action, reply = await dialog.chat(text,self.snapshot(),self.history)
                answer = self.apply_reply(rev,action,reply)
            except Exception:
                answer = '模型暂时不可用，可以直接说“开始画”或“暂停”。' if rev==self.rev else None
        if answer:
            self.history = (self.history + [dict(role='user',content=text),dict(role='assistant',content=answer)])[-8:]
        return answer
