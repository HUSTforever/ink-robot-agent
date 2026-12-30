import asyncio
import logging
import time
from pathlib import Path

from fastapi import FastAPI, Query, Request, Response, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from capabilities.drawing.inksteps import request_worker, prepare
from capabilities.drawing.plans import Plans
from capabilities.drawing.prompts import PromptCache
from capabilities.drawing.sketch import Sketch
from core.agent import Agent
from core.session import Session
from memory.wiki import Wiki
from settings import config
from robot_tools.status_query import StatusQuery
from providers import dialog, dify
from providers.controls import (COMMANDS, CancelRequest, PauseRequest, PrepareRequest,
                                ResumeRequest, StartRequest, check_origin, control,
                                control_result, read_png)

cache = Plans(request_worker)
prompt_cache = PromptCache()
app = FastAPI()
app.include_router(dify.router(cache, prompt_cache))
app.add_middleware(TrustedHostMiddleware, allowed_hosts=['localhost','127.0.0.1'])
default_session = None


def get_session():
    """Standalone browser page shares one connection-independent Session."""
    global default_session
    if default_session is None or default_session._closed:
        wiki = Wiki('web-' + config.memory.profile) if config.memory.enabled else None
        default_session = Session(cache, agent=Agent(wiki=wiki, hand_input=True), prompt_cache=prompt_cache)
    return default_session


@app.get('/api/health')
async def health():
    import os
    return dict(pid=os.getpid(), model=dialog.MODEL if dialog.available() else '本地指令')


@app.get('/api/status')
async def status(response: Response, include_image: bool = False, include_robot: bool = False,
                 include_plan: bool = False):
    response.headers['Cache-Control'] = 'no-store'
    return get_session().status_snapshot(include_image=include_image, include_robot=include_robot,
                                         include_plan=include_plan)


@app.post('/api/prepare')
async def prepare_drawing(request: Request, response: Response,
                          title: str = Query('我的画稿', min_length=1, max_length=80)):
    check_origin(request)
    png = await read_png(request)
    return control_result(response, await get_session().prepare(png, title=title))


@app.post('/api/start')
async def start(payload: StartRequest, request: Request, response: Response):
    return control(request, response, get_session(), payload)


@app.post('/api/cancel')
async def cancel(payload: CancelRequest, request: Request, response: Response):
    return control(request, response, get_session(), payload)


@app.post('/api/pause')
async def pause(payload: PauseRequest, request: Request, response: Response):
    return control(request, response, get_session(), payload)


@app.post('/api/resume')
async def resume(payload: ResumeRequest, request: Request, response: Response):
    return control(request, response, get_session(), payload)


@app.post('/api/plan')
async def plan(request: Request, include_trace: bool = True):
    started = time.perf_counter()
    data = await read_png(request)
    try:
        png = await asyncio.to_thread(prepare,data)
        key, status = await cache.get(png)
    except (FileNotFoundError, ConnectionRefusedError) as e:
        raise HTTPException(503,'InkSteps 未运行，请执行 ./run.sh ink') from e
    except ValueError as e:
        raise HTTPException(422,'无法提取笔画，请检查 PNG 格式和线条。') from e
    except Exception as e:
        logging.exception('Inference failed')
        raise HTTPException(503,'推理失败，请重试。') from e
    result = dict(plan_id=key, cache=status, elapsed_ms=round((time.perf_counter()-started)*1000, 2))
    if include_trace:
        result['trace'] = cache.traces[key]
    return result


# Keep preparations alive if their initiating client disconnects. The session,
# not that connection, owns the drawing and publishes the resulting plan.
_preparations = set()


@app.websocket('/ws')
async def websocket(ws: WebSocket):
    host = ws.headers.get('host') or ''
    if ws.headers.get('origin') not in (None,'http://'+host):
        return await ws.close()
    await ws.accept()
    session = get_session()
    queue = session.subscribe()
    try:
        await ws.send_json(session.plan_event())

        async def sender():
            while True:
                message = await queue.get()
                if message is None:
                    return
                await ws.send_json(message)

        async def prepare_image(payload, agent, revision):
            try:
                png = await asyncio.to_thread(payload.decode)
                if session.agent is not agent or agent.rev != revision:
                    result = dict(accepted=False, message='任务已更新，旧画稿已失效。')
                else:
                    result = await session.prepare(png, title=payload.title)
            except ValueError:
                result = dict(accepted=False, message='需要有效的 PNG 图片。')
            except Exception:
                logging.exception('WebSocket preparation failed')
                result = dict(accepted=False, message='画稿准备失败。')
            # The original browser may have disconnected during inference.
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(dict(result, type='control_result', action='prepare'))

        async def receiver():
            preparing = None
            while True:
                msg = await ws.receive_json()
                if not isinstance(msg, dict):
                    continue
                kind = msg.get('type')
                if kind == 'status':
                    try:
                        options = StatusQuery.model_validate({k: v for k, v in msg.items() if k != 'type'})
                    except ValueError:
                        await queue.put(dict(type='error', text='无效状态查询参数'))
                        continue
                    await queue.put(dict(type='status', **session.status_snapshot(**options.model_dump())))
                elif kind == 'prepare':
                    try:
                        payload = PrepareRequest.model_validate({k: v for k, v in msg.items() if k != 'type'})
                    except ValueError:
                        await queue.put(dict(type='control_result', action='prepare', accepted=False,
                                             message='无效画稿参数。'))
                        continue
                    if preparing is not None and not preparing.done():
                        await queue.put(dict(type='control_result', action='prepare', accepted=False,
                                             message='正在准备画稿。'))
                        continue
                    preparing = asyncio.create_task(
                        prepare_image(payload, session.agent, session.agent.rev))
                    _preparations.add(preparing)
                    preparing.add_done_callback(_preparations.discard)
                elif kind == 'coop_stroke':
                    error = session.coop_stroke(msg)
                    if error:
                        await queue.put(dict(type='answer', text=error))
                        await queue.put(session.tick_event())
                elif kind == 'ink_trial':
                    error = session.ink_trial.edit(msg)
                    if error:
                        await queue.put(dict(type='answer', text=error))
                elif kind == 'load':
                    session.cancel_pending()
                    session.cancel_narration()
                    session.agent.rev += 1
                    session.load_key(msg.get('id'))
                elif kind == 'cmd':
                    action = msg.get('action')
                    if (isinstance(action, str) and action in COMMANDS and
                            ('task_id' in msg or 'checkpoint_id' in msg)):
                        # Check the task before cancelling any activity in the live session.
                        schema = COMMANDS[action]
                        try:
                            payload = schema.model_validate(
                                {k: v for k, v in msg.items() if k not in ('type', 'action')})
                        except ValueError:
                            result = dict(accepted=False, message='无效控制参数。')
                        else:
                            result = payload.execute(session)
                        await queue.put(dict(result, type='control_result', action=action))
                        if not result['accepted']:
                            await queue.put(dict(type='answer', text=result['message']))
                    elif dialog.valid_action(action, session.agent.skill):
                        session.cancel_pending()
                        session.cancel_narration()
                        session.agent.rev += 1
                        session.command(action)
                elif kind == 'chat':
                    session.start_chat(str(msg.get('text',''))[:500])
                elif kind == 'sketch':
                    try:
                        sketch = Sketch.model_validate(msg.get('image'))
                    except ValueError:
                        session.publish_answer('简笔画格式错误，请检查图形和画布范围。')
                        session.publish_tick()
                    else:
                        session.accept_user_sketch(sketch, '画' + sketch.title)
                elif kind == 'interrupt':
                    session.interrupt()
                    session.publish_tick()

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


app.mount('/',StaticFiles(directory=Path(__file__).parent/'web',html=True))
