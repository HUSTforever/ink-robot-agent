"""Run on a fresh dedicated PiPER server. Uses configured chat and visual models."""
import asyncio
import base64
import json
from pathlib import Path

from websockets.asyncio.client import connect


async def main():
    output = Path(__file__).resolve().parents[1]/'.run'/'piper'
    output.mkdir(exist_ok=True, parents=True)
    prompt = '请用一条闭合折线画个居中的等腰三角形路标外框，只有三条边，不加任何其他细节。'
    async with asyncio.timeout(200), connect('ws://127.0.0.1:8766/ws') as ws:
        initial = json.loads(await ws.recv())
        assert initial['motion']['backend'] == 'mujoco'
        assert initial['state'] in ('ready', 'completed', 'cancelled')
        print(initial['provider'], prompt, flush=True)
        await ws.send(json.dumps(dict(type='chat', text=prompt)))
        ids = []
        frames = []
        async for raw in ws:
            msg = json.loads(raw)
            kind = msg['type']
            if kind == 'answer':
                print(msg['text'], flush=True)
            elif kind == 'plan':
                assert msg['task_id'] != initial['task_id']
                print(msg['title'], msg['total'], flush=True)
                (output/'plan.json').write_text(json.dumps(msg, ensure_ascii=False))
                for text in ('快一点', '快一点', '开始画'):
                    await ws.send(json.dumps(dict(type='chat', text=text)))
                    while True:
                        answer = json.loads(await ws.recv())
                        if answer['type'] == 'answer' and ('速度' in answer['text'] or '起始画板' in answer['text']):
                            print(answer['text'], flush=True)
                            break
            elif kind == 'stroke_completed':
                ids.append(msg['stroke_id'])
            elif kind == 'tick' and msg.get('visual'):
                v, motion = msg['visual'], msg['motion']
                frames.append(motion)
                if v['phase'] == 'paused':
                    raise RuntimeError(motion['fault'] or v['observation'])
                if v['phase'] == 'verified':
                    assert ids == list(range(1, msg['total']+1))
                    assert motion['contact_samples'] and motion['normal_n'] == 0
                    assert msg['state'] == 'completed'
                    (output/'board.png').write_bytes(base64.b64decode(msg['frame'].split(',')[1]))
                    (output/'motion.json').write_text(json.dumps(frames))
                    (output/'review.json').write_text(json.dumps(v, ensure_ascii=False, indent=2))
                    print('PASS', ids, motion, v, flush=True)
                    return
        raise RuntimeError('Connection closed before verification')


if __name__ == '__main__':
    asyncio.run(main())
