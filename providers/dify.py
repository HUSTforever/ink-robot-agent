"""Local Dify Chatflow adapter. One Session per conversation, shared with WebSocket."""
import asyncio
import base64
from collections import deque
import json
import logging
from hashlib import sha256
from time import monotonic
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import PlainTextResponse

from capabilities.drawing.sketch import Sketch, offline_sketch
from core.session import Session
from memory.wiki import Wiki, is_recall
from robot_tools.backend import validate_trace
from robot_tools.status_query import StatusQuery, describe
from settings import config
from providers import dialog, skills
from providers.controls import (CancelRequest, PauseRequest, ResumeRequest, StartRequest,
                                check_origin, control as apply_control, control_result, read_png)

DRAW_ACTION_DISPLAY = {
    'start': 'start', 'pause': 'pause', 'resume': 'resume', 'cancel': 'cancel',
    'finish': 'draw_all', 'draw_all': 'draw_all',
    'stroke': 'stroke', 'step': 'step', 'teach': 'teach',
    'auto': 'auto', 'faster': 'faster', 'slower': 'slower',
}
ERROR_TEXT = {
    '无效参数': '没有读懂这次的指令，请换个说法再试一次。',
    '无效技能': '没有这个技能包。',
    '未知技能': '没有这个技能包。',
    '无效画笔动作': '没有读懂这次的画笔动作，请换个说法再试一次。',
    '无效指令': '这个动作暂时不可用。',
    '每次只允许一个工具': '每次只能执行一个动作，请一次只说一件事。',
    '当前技能不允许这个工具': '当前技能不允许这个操作。',
    '画稿里有重复的线条': '画稿里有重复的线条，请换个说法再试一次。',
    '圆超出画布': '图形超出了画布范围，请换个说法再试一次。',
    '折线需要至少两个不同的点': '画稿里的折线太少，请换个说法再试一次。',
}


def readable_error(exc):
    text = ERROR_TEXT.get(str(exc), '没有读懂这次的画稿或指令。请换个说法再试一次。')
    return text[:120]


def action_call(action, skill=None):
    """Describe which canonical tool or skill an action will invoke."""
    if action.startswith('skill:'):
        name = action[6:]
        target = None if name in ('off', 'exit', 'none', '') else skills.get(name)
        return dict(tool='use_skill', skill=name if target else None,
                    title=target.title if target else '退出当前技能')
    if skill and skill.has_tool(action):
        return dict(tool=action, skill=skill.name, title=skill.title)
    if action in ('status', 'state'):
        return dict(tool='state', skill=None, title=None)
    if action == 'redraw':
        return dict(tool='redraw', skill=None, title=None)
    if skill:
        mapped = next((tool for tool in skill.tools if tool.action == action), None)
        if mapped:
            return dict(tool=mapped.name, skill=skill.name, title=skill.title)
    if action in DRAW_ACTION_DISPLAY:
        return dict(tool='draw_control', action=DRAW_ACTION_DISPLAY[action],
                    skill=None, title=None)
    return dict(tool=action, skill=None, title=None)


class Board:
    """Per-conversation Dify view state over a connection-agnostic Session."""

    def __init__(self, cache, prompt_cache=None):
        self.session = Session(cache, prompt_cache=prompt_cache)
        self.cache = cache
        self.last = monotonic()
        self.recent_runs = deque(maxlen=128)
        self.run, self.query = '', ''
        self.overridden = False
        self.draft = self.action = self.call = None
        self.reply = self.intro = ''
        self.model_expected = self.model_done = self.decision_done = False
        self.pending_route = None
        self.model_error = ''

    def accepts_workflow(self, run):
        return self.run == run and not self.overridden

    def prepare(self, run, text):
        if run in self.recent_runs:
            raise HTTPException(409, '本轮请求已处理。')
        self.recent_runs.append(run)
        self.overridden = False
        self.session.interrupt()
        self.immediate_reply = None
        self.checkpoint = None
        self.status_frame = None
        self.model_message = None
        self.model_started = False
        self.run, self.query = run, text
        self.draft = self.action = self.call = None
        self.reply = self.intro = self.model_error = ''
        self.model_expected = self.model_done = self.decision_done = False
        self.pending_route = None
        self.session.set_thinking(False)
        agent = self.session.agent
        if agent.wiki and is_recall(text):
            self.call = dict(tool='recent_drawings')
            self.pending_route = 'memory'
            return 'memory'
        result = dialog.fastpath(text, agent.skill, visual=bool(agent.visual))
        cached = False
        if result is None and not agent.wiki:
            try:
                result = self.session.prompt_cache.get(
                    text, dialog.MODEL, skill=agent.skill.name if agent.skill else None)
            except Exception:
                result = None
            if result is not None:
                cached = True
        if result is None:
            self.model_expected = True
            self.session.set_thinking(True)
            return 'llm'
        if isinstance(result, StatusQuery):
            return self.route(run, 'state', result)
        if isinstance(result, Sketch):
            token = self.route(run, None, result)
            if token == 'sketch' and cached:
                self.call = dict(tool='sketch', skill=None, title=None, cache=True)
            elif token == 'sketch':
                self.call = dict(tool='sketch', skill=None, title=None, example=True)
            return token
        tool = agent.skill.tool(result) if agent.skill and agent.skill.has_tool(result) else None
        if (tool.action if tool else result) in ('pause', 'cancel'):
            self.immediate_reply = self.session.command(result)
            agent.remember(text, self.immediate_reply)
        return self.route(run, result, None)

    def route(self, run, action, reply):
        if self.run != run:
            return 'chat'
        agent = self.session.agent
        if isinstance(reply, Sketch):
            if agent.sim.state in ('drawing', 'paused'):
                return self.chat_route(run, '请先取消当前绘画，再换画稿。')
            self.draft = reply
            self.call = dict(tool='sketch', skill=None, title=None)
            if not self.intro:
                self.intro = f'来看看「{reply.title}」的简笔画吧。'
            self.pending_route = 'sketch'
            return 'sketch'
        if action in ('status', 'state'):
            if isinstance(reply, StatusQuery):
                data = self.session.status_snapshot(**reply.model_dump())
                self.reply = describe(data)
                if reply.include_image:
                    self.status_frame = data['vision']['current_image'] or ''
            self.call = action_call(action, agent.skill)
            self.pending_route = 'progress'
            return 'progress'
        if action:
            self.call = action_call(action, agent.skill)
            self.action = action
            self.pending_route = 'control'
            return 'control'
        return self.chat_route(run, reply)

    def chat_route(self, run, text):
        if self.run != run:
            return 'chat'
        self.draft = None
        self.action = None
        self.call = None
        self.reply = text or '请再说一次。'
        self.session.agent.remember(self.query, self.reply)
        self.pending_route = 'chat'
        return 'chat'

    def call_text(self):
        call = self.call
        if not call:
            return ''
        tool = call['tool']
        if tool == 'use_skill':
            if call.get('skill') in (None, 'off', 'exit', 'none', ''):
                return '🧩 调用技能：use_skill（退出当前技能包）'
            return (f"🧩 调用技能：{call.get('title')}（{call['skill']}） · use_skill · "
                    '按需加载 SKILL.md 与 agent.yaml')
        if tool == 'sketch':
            if call.get('cache'):
                return '🛠 调用工具：sketch · 命中本地提示词缓存（跳过通用模型）'
            if call.get('example'):
                return '🛠 调用工具：sketch · 本地离线示例'
            return '🛠 调用工具：sketch · 生成目标简笔画'
        if tool == 'draw_control':
            return f"🛠 调用工具：draw_control(action={call.get('action')})"
        if call.get('skill'):
            return f"🛠 调用工具：{tool} · 技能「{call.get('title')}」专属"
        return f'🛠 调用工具：{tool}'


def router(cache, prompt_cache=None):
    api = APIRouter()
    boards = {}
    path = '/api/dify/{conversation}/{run}'

    def current(conversation, run, *, direct=False):
        board = boards.get(conversation)
        if not board or board.run != run or (board.overridden and not direct):
            raise HTTPException(409, '本轮请求已过期，请重试。')
        board.last = monotonic()
        return board

    async def begin(conversation, run, request):
        # Only server-side Dify nodes should initiate these requests.
        if request.headers.get('origin'):
            raise HTTPException(403)
        text = (await request.body()).decode('utf-8').strip()[:500]
        for key, b in list(boards.items()):
            if monotonic()-b.last > 3600 and b.session.agent.sim.state != 'drawing':
                removed = boards.pop(key, None)
                if removed is b:
                    await b.session.close()
        if conversation not in boards:
            if len(boards) >= 32:
                raise HTTPException(429, '活跃会话过多，请稍后重试。')
            draft = Board(cache, prompt_cache)
            if config.memory.enabled:
                draft.session.agent.wiki = Wiki(f'dify-{conversation}')
            board = boards.setdefault(conversation, draft)
            if board is not draft:
                await draft.session.close()
        else:
            board = boards[conversation]
        board.last = monotonic()
        return board, board.prepare(run, text)

    @api.post(path + '/prepare', response_class=PlainTextResponse)
    async def prepare(conversation: UUID, run: UUID, request: Request):
        board, token = await begin(conversation, run, request)
        return token

    @api.post(path + '/llm', response_class=PlainTextResponse)
    async def llm(conversation: UUID, run: UUID, request: Request):
        board = current(conversation, run)
        if not board.model_expected or board.model_started:
            raise HTTPException(409, '本轮无需调用通用模型。')
        board.model_started = True
        board.session.set_thinking(True)
        agent = board.session.agent
        try:
            if not dialog.available():
                board.model_error = '通用模型未配置，可以先使用本地指令或“示例小猫”。'
                return json.dumps({'error': 'not_configured'}, ensure_ascii=False)
            msg = await dialog.model_turn(board.query, agent.snapshot(), agent.history,
                                          skill=agent.skill, wiki=agent.wiki, current=lambda: board.accepts_workflow(run))
            if not board.accepts_workflow(run):
                return json.dumps({'error': 'stale'}, ensure_ascii=False)
            if not isinstance(msg, dict):
                raise ValueError('模型返回格式错误')
            # Only the final user-facing response / action belongs in the workflow.
            board.model_message = {k: msg[k] for k in ('role', 'content', 'tool_calls') if k in msg}
            return json.dumps(board.model_message, ensure_ascii=False)
        except Exception:
            logging.exception('Model gateway failed')
            if board.accepts_workflow(run):
                board.model_error = '通用模型暂时不可用，请稍后再试，或输入“示例小猫”/本地指令。'
            return json.dumps({'error': 'model_unavailable'}, ensure_ascii=False)
        finally:
            if board.accepts_workflow(run):
                board.model_done = True
                board.session.set_thinking(False)

    @api.post(path + '/decision', response_class=PlainTextResponse)
    async def decision(conversation: UUID, run: UUID, request: Request):
        board = current(conversation, run)
        if board.decision_done:
            raise HTTPException(409, '本轮意图已校验。')
        if not board.model_expected:
            board.decision_done = True
            return board.pending_route or 'chat'
        if not board.model_done:
            raise HTTPException(409, '本轮尚未请求通用模型。')
        board.decision_done = True
        raw = await request.body()
        current(conversation, run)
        agent = board.session.agent
        try:
            message = json.loads(raw)
            if not isinstance(message, dict):
                raise ValueError('模型返回格式错误')
            if 'error' in message:
                text = (board.model_error or
                        '通用模型暂时不可用，请稍后再试或使用本地指令。')[:120]
                return board.chat_route(board.run, text)
            if message != board.model_message:
                return board.chat_route(run, '本轮模型回执不匹配，请重新输入。')
            action, reply = dialog.decode(board.model_message, agent.skill)
            if isinstance(reply, Sketch) and not agent.wiki and board.session.prompt_cache is not None:
                try:
                    board.session.prompt_cache.put(
                        board.query, dialog.MODEL, reply,
                        skill=agent.skill.name if agent.skill else None)
                except Exception:
                    pass
        except Exception as exc:
            return board.chat_route(board.run, readable_error(exc))
        return board.route(board.run, action, reply)

    @api.post(path + '/intent', response_class=PlainTextResponse)
    async def intent(conversation: UUID, run: UUID, request: Request):
        # Compatibility endpoint for older Chatflows that delegate the model call here.
        board, token = await begin(conversation, run, request)
        if token != 'llm':
            board.decision_done = True
            return token
        agent = board.session.agent
        board.model_started = True
        board.session.set_thinking(True)
        model_reply = False
        try:
            action, reply = await dialog.chat(board.query, agent.snapshot(), agent.history,
                                              skill=agent.skill, wiki=agent.wiki, current=lambda: board.accepts_workflow(run))
            if not board.accepts_workflow(run):
                return 'chat'
            model_reply = isinstance(reply, Sketch)
            if model_reply and not agent.wiki and board.session.prompt_cache is not None:
                try:
                    board.session.prompt_cache.put(
                        board.query, dialog.MODEL, reply,
                        skill=agent.skill.name if agent.skill else None)
                except Exception:
                    pass
        except Exception:
            action, reply = None, offline_sketch(board.query) or '暂时无法生成画稿。可以先试试“示例小猫”。'
        finally:
            if board.accepts_workflow(run):
                board.model_done = True
                board.session.set_thinking(False)
        if not board.accepts_workflow(run):
            return 'chat'
        board.decision_done = True
        return board.route(run, action, reply)

    @api.post(path + '/call', response_class=PlainTextResponse)
    async def call(conversation: UUID, run: UUID):
        return current(conversation, run).call_text()

    @api.post(path + '/intro', response_class=PlainTextResponse)
    async def intro(conversation: UUID, run: UUID):
        board = current(conversation, run)
        if not board.draft:
            raise HTTPException(409, '本轮没有画稿。')
        return (board.intro.strip() +
                '\n\nInkSteps 正在规划笔顺与轨迹，请稍等。')

    @api.post(path + '/image')
    async def image(conversation: UUID, run: UUID):
        draft = current(conversation, run).draft
        if not draft:
            raise HTTPException(409, '本轮没有画稿。')
        return Response(draft.png(), media_type='image/png',
                        headers={'Content-Disposition': 'attachment; filename="sketch.png"'})

    @api.post(path + '/memory', response_class=PlainTextResponse)
    async def memory(conversation: UUID, run: UUID):
        board = current(conversation, run)
        if board.pending_route != 'memory' or not board.decision_done:
            raise HTTPException(409, '本轮没有作品查询。')
        answer = await asyncio.to_thread(board.session.agent.wiki.recent_answer)
        current(conversation, run)
        return answer

    @api.post(path + '/plan')
    async def plan(conversation: UUID, run: UUID):
        board = current(conversation, run)
        if not board.decision_done or not board.draft:
            raise HTTPException(409, '本轮没有可规划的画稿。')
        try:
            png = await asyncio.to_thread(board.draft.png)
            key, status = await cache.get(png)
        except Exception:
            logging.exception('Dify planning failed')
            current(conversation, run)
            return dict(error='planning_failed')
        current(conversation, run)
        return dict(plan_id=key, cache=status)

    @api.post(path + '/load', response_class=PlainTextResponse)
    async def load(conversation: UUID, run: UUID, payload: dict, with_link: bool = False):
        board = current(conversation, run)
        draft = board.draft
        key = payload.get('plan_id')
        if not board.decision_done:
            raise HTTPException(409, '请先校验本轮画稿。')
        if payload.get('error') == 'planning_failed':
            return 'InkSteps 暂时无法规划，请稍后重新描述画稿。'
        if not draft or not isinstance(key, str) or cache.ids.get(sha256(draft.png()).digest()) != key:
            return '画稿与规划结果不匹配，请重新描述画面。'
        strokes = cache.traces.get(key)
        try:
            validate_trace(strokes)
        except ValueError:
            return '画稿轨迹无效，请重新规划。'
        groups = len({stroke['group'] for stroke in strokes})
        caption = f'「{draft.title}」已规划好，共 {len(strokes)} 笔、{groups} 组。说“开始画”，模型会核对画板并控制绘制。'
        answer = board.session.load_trace(strokes, draft.title, target=draft.png(),
                                          source=board.query, answer=caption)
        if answer == caption:
            board.draft = None
            board.reply = caption
            if with_link:
                return caption + f"\n\n[查看实时画板](http://127.0.0.1:8765/?dify={conversation})"
        return answer

    @api.post(path + '/control', response_class=PlainTextResponse)
    async def control(conversation: UUID, run: UUID):
        board = current(conversation, run)
        if not board.decision_done or not board.action:
            raise HTTPException(409, '本轮没有待执行的控制指令。')
        action = board.action
        board.action = None
        if board.immediate_reply is not None:
            return board.immediate_reply
        answer = board.session.command(action)
        board.session.agent.remember(board.query, answer)
        return answer

    def direct_control(conversation, run, payload, request, response):
        board = current(conversation, run, direct=True)
        result = apply_control(request, response, board.session, payload)
        if result['accepted']:
            # Prevent pending workflow commands and late model replies in this
            # turn from undoing a direct pause. Keep direct controls available.
            board.overridden = True
        return result

    @api.post(path + '/drawing/prepare')
    async def prepare_drawing(conversation: UUID, run: UUID, request: Request, response: Response,
                              title: str = Query('我的画稿', min_length=1, max_length=80)):
        check_origin(request)
        png = await read_png(request)
        board = current(conversation, run, direct=True)
        # Once a direct planner owns this turn, its old workflow must not send
        # an independent start or load while inference is in flight.
        previous = board.overridden
        board.overridden = True
        result = await board.session.prepare(png, title=title)
        current(conversation, run, direct=True)
        if result.get('error') in ('busy', 'invalid_title') or not png:
            # Synchronous rejections did not take ownership of this turn.
            board.overridden = previous
        return control_result(response, result)

    @api.post(path + '/start')
    async def start(conversation: UUID, run: UUID, payload: StartRequest,
                    request: Request, response: Response):
        return direct_control(conversation, run, payload, request, response)

    @api.post(path + '/cancel')
    async def cancel(conversation: UUID, run: UUID, payload: CancelRequest,
                     request: Request, response: Response):
        return direct_control(conversation, run, payload, request, response)

    @api.post(path + '/pause')
    async def pause(conversation: UUID, run: UUID, payload: PauseRequest,
                    request: Request, response: Response):
        return direct_control(conversation, run, payload, request, response)

    @api.post(path + '/resume')
    async def resume(conversation: UUID, run: UUID, payload: ResumeRequest,
                     request: Request, response: Response):
        return direct_control(conversation, run, payload, request, response)

    @api.get(path + '/status')
    async def status(conversation: UUID, run: UUID, response: Response, include_image: bool = False,
                     include_robot: bool = False, include_plan: bool = False):
        response.headers['Cache-Control'] = 'no-store'
        return current(conversation, run, direct=True).session.status_snapshot(
            include_image=include_image, include_robot=include_robot, include_plan=include_plan)

    @api.post(path + '/capture')
    async def capture(conversation: UUID, run: UUID):
        board = current(conversation, run)
        if not board.decision_done or board.pending_route not in ('progress', 'control'):
            raise HTTPException(409, '当前轮次没有画板观察。')
        if board.status_frame is not None:
            if not board.status_frame:
                return PlainTextResponse('当前还没有实际画板快照。')
            return Response(base64.b64decode(board.status_frame.split(',', 1)[1]), media_type='image/png',
                            headers={'Content-Disposition': 'attachment; filename="status.png"'})
        visual = board.session.agent.visual
        if not visual or not visual.review:
            return PlainTextResponse('尚未开始视觉核对。')
        board.checkpoint = visual.review
        png = await asyncio.to_thread(board.checkpoint.preview)
        current(conversation, run)
        return Response(png, media_type='image/png',
                        headers={'Content-Disposition': 'attachment; filename="checkpoint.png"'})

    @api.post(path + '/verdict', response_class=PlainTextResponse)
    async def verdict(conversation: UUID, run: UUID):
        board = current(conversation, run)
        if board.status_frame is not None:
            return '查询时的实际画板。' if board.status_frame else '当前还没有实际画板快照。'
        checkpoint = board.checkpoint
        if not checkpoint:
            return '等待开始绘画。'
        try:
            await asyncio.wait_for(checkpoint.done.wait(), timeout=2.5)
        except TimeoutError:
            pass
        current(conversation, run)
        return '送审截图（左侧预期，右侧实际）\n' + checkpoint.description

    @api.post(path + '/timeline', response_class=PlainTextResponse)
    async def timeline(conversation: UUID, run: UUID):
        visual = current(conversation, run).session.agent.visual
        if not visual or not visual.history:
            return ''
        return '最近核对记录  ' + ' → '.join(visual.history[-6:])

    @api.post(path + '/progress', response_class=PlainTextResponse)
    async def progress(conversation: UUID, run: UUID):
        board = current(conversation, run)
        if board.pending_route == 'progress':
            if not board.reply:
                board.reply = board.session.status(board.query)
            return board.reply
        return board.session.status()

    @api.post(path + '/reply', response_class=PlainTextResponse)
    async def reply(conversation: UUID, run: UUID):
        return current(conversation, run).reply

    @api.websocket('/ws/dify/{conversation}')
    async def watch(ws: WebSocket, conversation: UUID):
        board = boards.get(conversation)
        host = ws.headers.get('host') or ''
        if not board or ws.headers.get('origin') not in (None, 'http://'+host):
            return await ws.close()
        await ws.accept()
        if boards.get(conversation) is not board:
            return await ws.close()
        session = board.session
        queue = session.subscribe()
        try:
            await ws.send_json(session.plan_event())

            async def sender():
                while True:
                    message = await queue.get()
                    if message is None:
                        return
                    await ws.send_json(message)

            async def receiver():
                try:
                    while True:
                        await ws.receive_text()
                except WebSocketDisconnect:
                    return

            tasks = [asyncio.create_task(sender()), asyncio.create_task(receiver())]
            try:
                done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                for task in done:
                    task.result()
            except (WebSocketDisconnect, ValueError, RuntimeError, ConnectionError):
                pass
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            session.unsubscribe(queue)

    return api
