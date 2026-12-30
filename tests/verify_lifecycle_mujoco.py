"""Live PNG → V12 → MuJoCo lifecycle. Only visual approval is stubbed.

Run .venv/bin/python tests/verify_lifecycle_mujoco.py [--sdk] [output-dir].
Requires the bundled V12 runtime, bubblewrap and local MuJoCo dependencies.
"""
import argparse
import asyncio
import base64
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import perf_counter
from unittest.mock import patch

from PIL import ImageChops, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from capabilities.drawing.inksteps import Engine, sample_png
from capabilities.drawing.plans import Plans
from core.agent import Agent
from core.session import Session
from hardware.mujoco.backend import CONTACT, Piper
from providers import dialog, visual
from robot_tools.canvas import reference
import visual_fixture


async def wait_until(sim, condition):
    while not condition():
        assert not sim.fault, sim.fault
        await asyncio.sleep(.01)


def in_stroke(sim, number):
    return (sim.state == 'drawing' and sim.index + 1 == number and sim.force > CONTACT
            and .05 < sim.elapsed / sim.strokes[sim.index]['ms'][-1] < .95)


def capture(session, output, name):
    state = session.status_snapshot(include_image=True, include_robot=True)
    assert state['robot'] == dict(session.agent.sim.telemetry(), units=state['robot']['units'])
    image = state['vision']['current_image']
    assert image.startswith('data:image/png;base64,')
    (output / name).write_bytes(base64.b64decode(image.split(',', 1)[1], validate=True))
    return state


def excess(first, second):
    return sum(ImageChops.subtract(second.filter(ImageFilter.MinFilter(5)), first).histogram()[129:])


async def verify(output, engine, sdk=False):
    source = sample_png()
    if not source:
        raise FileNotFoundError('缺少圆窗小屋 PNG 样本，请先安装 V12 数据')
    output.mkdir(parents=True, exist_ok=True)
    (output/'source.png').write_bytes(source)
    report = dict(backend='mujoco', visual='offline approval stub', model='InkSteps V12 Engine.run',
                  source_sha256=sha256(source).hexdigest(), speed=4, inference=[], preparations=[])
    inferred = []

    async def infer(data):
        start = perf_counter()
        trace = await engine.run(data)
        inferred.append(trace)
        report['inference'].append(dict(seconds=round(perf_counter()-start, 3),
                                        input_sha256=sha256(data).hexdigest(), strokes=len(trace)))
        return {'trace': trace}

    backend = Piper
    if sdk:
        from hardware.piper_sdk.backend import SdkPiper
        from importlib.metadata import version
        backend = SdkPiper
        report.update(transport='piper_sdk_virtual', piper_sdk=version('piper-sdk'))
    agent = Agent(backend_factory=backend)
    session = Session(Plans(infer), agent=agent)
    events = session.subscribe(asyncio.Queue())

    async def prepare():
        old_id = session.agent.task_id
        calls = len(inferred)
        started = perf_counter()
        ready = await session.prepare(source, title='圆窗小屋')
        assert ready['accepted'] and ready['task_id'] != old_id, ready
        sim = session.agent.sim
        sim.teaching, sim.speed = False, report['speed']
        assert isinstance(sim, Piper) and sim.state == 'ready' and sim.data.time == 0
        assert inferred and sim.strokes == inferred[-1] and len(sim.strokes) == 20
        assert session.agent.task_id == ready['task_id']
        report['preparations'].append(dict(task_id=ready['task_id'], state=sim.state,
            seconds=round(perf_counter()-started, 3), cache_hit=calls == len(inferred),
            strokes=len(sim.strokes), groups=session.agent.total_groups()))
        print('Ready', report['preparations'][-1], flush=True)
        return ready['task_id'], sim

    try:
        first, sim = await prepare()
        assert session.start(task_id=first)['accepted']
        assert not session.start(task_id=first)['accepted']
        await wait_until(sim, lambda: in_stroke(sim, 1))
        pause = session.pause(task_id=first)
        assert pause['accepted'] and pause['phase'] == 'paused'
        point = pause['checkpoint']
        stopped = capture(session, output, 'paused.png')
        await asyncio.sleep(.25)
        assert sim.telemetry() == point['robot']
        resumed = session.resume(task_id=first, checkpoint_id=point['checkpoint_id'])
        assert resumed['accepted'] and resumed['phase'] == 'checking'
        await wait_until(sim, lambda: in_stroke(sim, 2))
        moving = capture(session, output, 'before-cancel.png')
        assert moving['robot']['seconds'] > stopped['robot']['seconds']
        assert moving['vision']['current_image'] != stopped['vision']['current_image']
        before = sim.telemetry()
        cancelled = session.cancel(task_id=first)
        assert cancelled['accepted'] and sim.state == 'cancelled', cancelled
        frozen = sim.telemetry()
        assert not session.resume(task_id=first, checkpoint_id=point['checkpoint_id'])['accepted']
        assert not session.start(task_id=first)['accepted']
        await asyncio.sleep(.5)
        assert sim.state == 'cancelled' and sim.telemetry() == frozen == before
        report['interrupted'] = dict(paused_at=point, resume_phase=resumed['phase'],
            cancel_stroke=moving['index']+1, cancel_elapsed_ms=moving['elapsed'], robot=frozen,
            cancel_state=sim.state, stable_after_cancel_s=.5, resume_after_cancel_rejected=True,
            duplicate_start_rejected=True, start_after_cancel_rejected=True)
        print('Cancelled, frozen for 0.5 s', flush=True)

        second, sim = await prepare()
        assert second != first
        assert not session.start(task_id=first)['accepted']
        assert not session.resume(task_id=first, checkpoint_id=point['checkpoint_id'])['accepted']
        start = session.start(task_id=second)
        assert start['accepted'], start
        assert not session.cancel(task_id=first)['accepted']
        await wait_until(sim, lambda: sim.state == 'completed')
        final = capture(session, output, 'completed.png')
        assert final['visual']['phase'] == 'verified' and final['index'] == final['total'] == 20
        assert sim.motion is None and not sim.fault and sim.force == 0 and sim.samples > 0
        if sdk:
            robot = final['robot']
            steps = round(sim.data.time / sim.m.opt.timestep)
            assert robot['transport'] == 'piper_sdk_virtual'
            assert robot['command_frames'] == robot['feedback_frames'] == 3 * steps > 0
        messages = [events.get_nowait() for _ in range(events.qsize())]
        completed = [e['task_id'] for e in messages if e['type'] == 'drawing_completed']
        assert completed == [second], completed
        task_events = [e for e in messages if e.get('task_id') == second]
        ids = [e['stroke_id'] for e in task_events if e['type'] == 'stroke_completed']
        ends = [e['stroke_id'] for e in task_events if e['type'] == 'group_completed']
        assert ids == list(range(1, 21)), ids
        assert ends == [2, 5, 17, 19, 20], ends
        expected = reference(sim.strokes, sim.index, sim.elapsed)
        expected.save(output/'expected.png')
        actual = sim.canvas.image
        report['finished'] = dict(task_id=second, state=sim.state, phase=final['visual']['phase'],
            stale_start_resume_cancel_rejected=True, stroke_ids=ids, group_ends=ends,
            completion_events=completed, robot=sim.telemetry(), pixel_sha256=sha256(actual.tobytes()).hexdigest(),
            missing_pixels_outside_2px=excess(expected, actual), extra_pixels_outside_2px=excess(actual, expected))
        (output/'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2,
                                                      allow_nan=False)+'\n')
        print('PASS', report['finished'], flush=True)
    finally:
        await session.close()


async def main(output, sdk=False):
    engine = Engine()
    try:
        with patch.object(dialog, 'available', return_value=False), patch.object(visual, 'inspect', visual_fixture.inspect):
            async with asyncio.timeout(240):
                await verify(output, engine, sdk)
    finally:
        await engine.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sdk', action='store_true', help='Use AgileX SDK on virtual CAN')
    parser.add_argument('output', nargs='?', type=Path)
    args = parser.parse_args()
    name = 'piper-sdk-check' if args.sdk else 'lifecycle-check'
    asyncio.run(main(args.output or ROOT/'.run'/name, args.sdk))
