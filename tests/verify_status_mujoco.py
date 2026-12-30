"""Offline, live Session + MuJoCo status verification. Visual verdicts are stubbed.

Run from robot-agent with .venv/bin/python tests/verify_status_mujoco.py [output-dir].
"""
import asyncio
import base64
import json
import sys
import time
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.agent import Agent
from core.session import Session
from hardware.mujoco.backend import Piper
from providers import dialog, visual
from robot_tools.canvas import reference
import visual_fixture


def decode(url):
    prefix, data = url.split(',', 1)
    assert prefix == 'data:image/png;base64'
    raw = base64.b64decode(data, validate=True)
    with Image.open(BytesIO(raw)) as image:
        assert image.format == 'PNG' and image.size == (360, 360)
        return image.convert('L').tobytes(), raw


def read(session):
    sim = session.agent.sim
    started = time.perf_counter()
    s = session.status_snapshot(include_image=True, include_robot=True, include_plan=True)
    latency = (time.perf_counter() - started) * 1000
    json.dumps(s, allow_nan=False)
    r = s['robot']
    assert r['backend'] == 'mujoco' and not r['fault'], r
    assert s['index'] == sim.index and s['state'] == sim.state
    assert len(r['joints']) == 6 and r['joints'] == sim.data.qpos.tolist()
    assert r['tcp'] == sim.data.site('tcp').xpos.tolist()
    assert r['seconds'] == round(sim.data.time, 3)
    current, _ = decode(s['vision']['current_image'])
    expected, _ = decode(s['vision']['expected_image'])
    assert current == sim.canvas.image.tobytes()
    assert expected == reference(sim.strokes, sim.index, sim.elapsed).tobytes()
    return s, latency


async def verify(output):
    agent = Agent(backend_factory=Piper)
    agent.sim.teaching = False
    agent.sim.speed = 4
    session = Session(None, agent=agent)
    records, costs, times = {}, [], []
    output.mkdir(parents=True, exist_ok=True)

    def sample():
        status, cost = read(session)
        costs.append(cost)
        times.append(status['robot']['seconds'])
        return status

    def save(name, status):
        pixels, raw = decode(status['vision']['current_image'])
        (output / f'{name}.png').write_bytes(raw)
        records[name] = {key: status[key] for key in ('state', 'index', 'elapsed', 'timestamp')}
        records[name].update(png=f'{name}.png', ink_pixels=sum(p < 128 for p in pixels),
                             robot=status['robot'])
        print(name, status['index'], status['robot']['seconds'], records[name]['ink_pixels'], flush=True)

    try:
        session.command('start')
        initial = sample()
        save('before', initial)
        while True:
            await asyncio.sleep(.1)
            s = sample()
            if s['state'] == 'completed':
                save('after', s)
                break
            if s['state'] != 'drawing' or s['robot']['normal_n'] <= .02 or not s['elapsed']:
                continue
            if 'moving' not in records and s['index'] >= 5:
                save('moving', s)
                session.command('pause')
                stopped = sample()
                assert stopped['state'] == 'paused'
                await asyncio.sleep(.5)
                held = sample()
                save('paused', held)
                assert held['state'] == 'paused'
                for key in ('robot', 'vision', 'index', 'elapsed'):
                    assert s[key] == stopped[key] == held[key], key
                session.command('resume')
            elif 'paused' in records and 'resumed' not in records and s['index'] >= 12:
                save('resumed', s)
        assert s['index'] == s['total'] == 20 and s['visual']['phase'] == 'verified'
        assert s['robot']['normal_n'] == 0
        assert times == sorted(times)
        phases = [records[k] for k in ('before', 'moving', 'resumed', 'after')]
        counts = [p['ink_pixels'] for p in phases]
        assert counts[0] == 0 and all(a < b for a, b in zip(counts, counts[1:]))
        for a, b in zip(phases, phases[1:]):
            assert a['robot']['joints'] != b['robot']['joints']
        report = dict(title=s['title'], backend='mujoco', visual='offline stub', speed=4,
                      samples=len(times), pause_check_s=.5, status_call_ms={
                          'mean': round(sum(costs)/len(costs), 3), 'max': round(max(costs), 3)},
                      checks=['qpos', 'tcp', 'current PNG', 'expected PNG', 'simulation time',
                              'pause stability', 'resumed motion', '20 strokes completed'],
                      snapshots=records)
        (output / 'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n')
        print('PASS', len(times), 'samples', report['status_call_ms'])
    finally:
        await session.close()


async def main(output):
    with patch.object(visual, 'inspect', visual_fixture.inspect), patch.object(dialog, 'available', return_value=False):
        async with asyncio.timeout(180):
            await verify(output)


if __name__ == '__main__':
    asyncio.run(main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / '.run' / 'status-check'))
