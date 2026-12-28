import asyncio
import logging
import time
from pathlib import Path
from capabilities.drawing.plans import Plans

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from capabilities.drawing.inksteps import request_worker, prepare
from core.agent import Agent
from providers.dialog import TOOLS

cache = Plans(request_worker)
plans = cache.traces
app = FastAPI()
app.add_middleware(TrustedHostMiddleware, allowed_hosts=['localhost','127.0.0.1'])


@app.get('/api/health')
async def health():
    import os
    from providers import dialog
    return dict(pid=os.getpid(), model=dialog.MODEL if dialog.KEY else '本地指令')


@app.post('/api/plan')
async def plan(request: Request, include_trace: bool = True):
    started = time.perf_counter()
    if request.headers.get('content-type') != 'image/png':
        raise HTTPException(415,'需要 image/png')
    data = bytearray()
    async for chunk in request.stream():
        if len(data)+len(chunk)>10*1024**2:
            raise HTTPException(413,'图片不能超过 10 MB')
        data.extend(chunk)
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
        result['trace'] = plans[key]
    return result


@app.websocket('/ws')
async def websocket(ws: WebSocket):
    if ws.headers.get('origin') not in (None,'http://'+ws.headers['host']):
        return await ws.close()
    await ws.accept()
    a = Agent()
    queue = asyncio.Queue()
    await ws.send_json(a.plan())

    async def receive():
        try:
            while True:
                await queue.put(await ws.receive_json())
        except (WebSocketDisconnect,ValueError):
            await queue.put(None)

    async def respond(text):
        answer = await a.talk(text)
        if answer:
            await queue.put(dict(type='_answer',text=answer,rev=a.rev))

    reader = asyncio.create_task(receive())
    pending = None
    last = time.monotonic()
    try:
        while True:
            try:
                msg = await asyncio.wait_for(queue.get(),.04 if a.sim.state=='drawing' else 2)
            except TimeoutError:
                msg = {}
            if msg is None:
                break
            now = time.monotonic()
            s = a.sim
            start = s.index
            events = s.advance(min(100,(now-last)*1000))
            last = now
            for event in events:
                if event=='stroke_completed':
                    start += 1
                await ws.send_json(dict(type=event,stroke_id=start,**a.snapshot()))
            if 'group_completed' in events:
                line = ('画好啦！一共画了 %d 笔。'%s.index if s.state=='completed' else
                        '这一步画好了，说“继续”开始下一步。' if s.teaching else
                        s.strokes[s.index].get('text',''))
                if line:
                    await ws.send_json(dict(type='answer',text=line))
            kind = msg.get('type')
            answer = None
            if kind in ('load','cmd','chat','interrupt') and pending:
                pending.cancel()
            if kind=='load':
                key = msg.get('id')
                if s.state in ('drawing','paused'):
                    answer='请先取消当前绘画。'
                elif key=='sample' or key in plans:
                    if key=='sample':
                        a = Agent()
                    else:
                        a.load(plans[key],'我的画稿')
                    await ws.send_json(a.plan())
                else:
                    answer='画稿已过期，请重新上传。'
            elif kind=='cmd' and msg.get('action') in TOOLS:
                answer = a.command(msg['action'])
            elif kind=='chat':
                pending = asyncio.create_task(respond(str(msg.get('text',''))[:500]))
            elif kind=='_answer' and msg.get('rev')==a.rev:
                answer = msg['text']
            elif kind=='interrupt':
                a.rev += 1
            if answer:
                await ws.send_json(dict(type='answer',text=answer))
            if msg or events or s.state=='drawing':
                await ws.send_json(dict(type='tick',**a.snapshot()))
    except (WebSocketDisconnect,RuntimeError):
        pass
    finally:
        reader.cancel()
        if pending:
            pending.cancel()


app.mount('/',StaticFiles(directory=Path(__file__).parent/'web',html=True))
