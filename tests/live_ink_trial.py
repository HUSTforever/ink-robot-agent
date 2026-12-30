"""Live paper-interference check on a dedicated MuJoCo server with a finished drawing.

Uses the configured chat/vision model to compare the unmarked board (control) with a
manually added line, then verifies that clearing the mark restores the exact frame.
"""
import argparse
import base64
import json
from pathlib import Path

from websockets.sync.client import connect


def tick(ws):
    while True:
        msg = json.loads(ws.recv(timeout=90))
        if msg['type'] == 'tick' and not msg['ink_trial']['checking']:
            return msg


def check(ws, task_id, action='check', points=None):
    payload = dict(type='ink_trial', task_id=task_id, action=action)
    if points is not None:
        payload['points'] = points
    ws.send(json.dumps(payload))
    return tick(ws)


def verify(ws, task_id):
    result = ''
    for attempt in range(3):
        msg = check(ws, task_id)
        result = msg['ink_trial']['result']
        if result.startswith(('模型判定相符', '模型建议暂停')):
            return msg
        print(f'retry {attempt + 1}: {result}', flush=True)
    raise RuntimeError('模型核对连续失败：' + result)


def main(port):
    output = Path(__file__).resolve().parents[1] / '.run' / 'piper' / 'ink-live'
    output.mkdir(exist_ok=True, parents=True)
    with connect(f'ws://127.0.0.1:{port}/ws') as ws:
        initial = json.loads(ws.recv(timeout=10))
        assert initial['motion']['backend'] == 'mujoco', '该端口未启用 MuJoCo'
        assert initial['state'] == 'completed', '需要已完成的专用测试画稿'
        assert initial['visual']['phase'] == 'verified', '需要已核对完成的画稿'
        task_id = initial['task_id']
        if initial['ink_trial']['count']:
            initial = check(ws, task_id, 'clear')
        original = initial['frame']
        (output / 'control.png').write_bytes(base64.b64decode(original.split(',', 1)[1]))

        msg = verify(ws, task_id)
        assert msg['ink_trial']['result'].startswith('模型判定相符'), msg['ink_trial']
        control_result = msg['ink_trial']['result']
        print('control:', control_result, flush=True)

        marked = check(ws, task_id, 'add', [[23, 30], [325, 323]])
        assert marked['ink_trial']['count'] == 1
        assert marked['frame'] != original
        (output / 'extra.png').write_bytes(
            base64.b64decode(marked['frame'].split(',', 1)[1]))
        msg = verify(ws, task_id)
        assert msg['ink_trial']['result'].startswith('模型建议暂停'), msg['ink_trial']
        marked_result = msg['ink_trial']['result']
        print('marked:', marked_result, flush=True)
        (output / 'checked.png').write_bytes(
            base64.b64decode(msg['frame'].split(',', 1)[1]))

        cleared = check(ws, task_id, 'clear')
        assert cleared['ink_trial']['count'] == 0
        assert cleared['frame'] == original, '清除添笔后画板未恢复'
        summary = dict(port=port, title=initial['title'], control=control_result,
                       marked=marked_result, restored=True)
        (output / 'summary.json').write_text(
            json.dumps(summary, ensure_ascii=False, indent=2))
        print('PASS', json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8766)
    main(parser.parse_args().port)
