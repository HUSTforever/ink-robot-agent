"""Run against ./run.sh with .venv/bin/python tests/live.py."""
import asyncio
import json
from pathlib import Path
import httpx
from websockets.asyncio.client import connect


async def main():
    async with connect('ws://127.0.0.1:8765/ws') as ws:
        async def send(**msg):
            await ws.send(json.dumps(msg))

        async def until(kind, **fields):
            async with asyncio.timeout(15):
                while True:
                    m = json.loads(await ws.recv())
                    if m['type']==kind and all(m.get(k)==v for k,v in fields.items()):
                        return m
        initial = await until('plan')
        assert len(initial['strokes'])==20
        # 独立网页共享同一个默认 Session，先取消/重载示例画稿以便重复运行本脚本。
        await send(type='cmd', action='cancel')
        await send(type='load', id='sample')
        async with asyncio.timeout(15):
            while True:
                plan = json.loads(await ws.recv())
                if plan['type']=='plan' and plan['task_id'] != initial['task_id']:
                    break
        assert len(plan['strokes'])==20 and plan['state']=='ready', plan['state']
        async with httpx.AsyncClient(timeout=160,trust_env=False) as client:
            url='http://127.0.0.1:8765/api/plan'
            headers={'content-type':'image/png'}
            assert (await client.post(url,content=b'bad',headers=headers)).status_code==422
            png=Path('../ink-steps/版本/看图落笔12/blind/69880a4f306d.png').read_bytes()
            job=asyncio.create_task(client.post(url,content=png,headers=headers))
            await send(type='chat',text='画到哪了')
            assert '0/20' in (await until('answer'))['text']
            data=(await job).raise_for_status().json()
            assert len(data['trace'])==20
            print('首个请求',data['cache'],data['elapsed_ms'],'ms')
            times=[]
            for _ in range(10):
                hit=(await client.post(url+'?include_trace=false',content=png,headers=headers)).raise_for_status().json()
                assert hit['cache']=='hit' and hit['plan_id']==data['plan_id'] and 'trace' not in hit
                times.append(hit['elapsed_ms'])
            print('缓存命中服务端耗时 ms',times)
        await send(type='load',id=data['plan_id'])
        await until('plan',name='我的画稿')
        for text in ('快一点','快一点','开始画'):
            await send(type='chat',text=text)
            await until('answer')
        await until('tick',state='drawing',speed=4)
        await send(type='chat',text='暂停')
        await until('tick',state='paused')
        await send(type='chat',text='继续')
        ids=[]
        groups=[]
        async with asyncio.timeout(150):
            async for line in ws:
                msg=json.loads(line)
                if msg['type']=='stroke_completed':ids.append(msg['stroke_id'])
                if msg['type']=='group_completed':groups.append(msg['stroke_id'])
                if msg['type']=='drawing_completed':break
        assert ids==list(range(1,21)) and groups==[2,5,17,19,20], (ids,groups)
        print('PASS: PNG → plan → chat controls → 20 strokes / 5 groups')
asyncio.run(main())
