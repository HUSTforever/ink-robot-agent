"""Live ROS 2 MuJoCo Session pause/resume verification with offline vision.

Run inside the ROS 2 environment:

    source /home/zdl/cx/ros2/env.sh
    cd robot-agent
    python3 tests/verify_pause_resume_ros2.py [output-dir]

Starts its own ``inksteps_piper_sim`` node on an isolated ROS_DOMAIN_ID.  The
same session is compared with a continuous run through the ROS 2 transport;
visual verdicts are local stubs (no network or device commands).
"""
import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from time import perf_counter
from unittest.mock import patch

from PIL import ImageChops

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from core.agent import Agent
from core.session import Session
from robot_tools.aio import timeout as aio_timeout
from hardware.ros2.backend import Ros2Piper
import visual_fixture
from providers import dialog, visual

STROKES = (1, 10, 20)
SPEED = 3


def final_state(agent, ids, filename):
    sim = agent.sim
    assert not sim.fault and sim.state == 'completed' and agent.visual.phase == 'verified'
    assert sim.force == 0 and sim.index == len(sim.strokes) == 20
    image = sim.canvas.image.copy()
    image.save(filename)
    return image, dict(png=filename.name, stroke_ids=ids,
                       pixel_sha256=sha256(image.tobytes()).hexdigest(), robot=sim.telemetry())


def baseline(output):
    agent = Agent(backend_factory=Ros2Piper)
    agent.sim.teaching = False
    agent.command('start')
    events = visual_fixture.complete(agent)
    ids = [e['stroke_id'] for e in events if e['type'] == 'stroke_completed']
    return final_state(agent, ids, output / 'continuous.png')


def position(sim):
    return (sim.index, sim.elapsed, sim.telemetry(), sim.canvas.image.tobytes(), sim._last_ink)


async def interrupt(session, output, reviewed, release):
    agent = session.agent
    sim = agent.sim
    number = sim.index + 1
    held_position = position(sim)
    frozen_clock = sim.telemetry()['seconds']
    start = perf_counter()
    pause = session.pause(task_id=agent.task_id)
    stopped = perf_counter()
    assert pause['accepted'] and sim.state == 'paused' and agent.visual.phase == 'paused', pause
    point = pause['checkpoint']
    assert point['stroke_id'] == number and point['elapsed_ms'] == sim.elapsed
    assert point['robot'] == sim.telemetry() and point['checkpoint_id']
    assert position(sim) == held_position
    await asyncio.sleep(.50)
    held_ms = (perf_counter() - stopped) * 1000
    assert sim.state == 'paused' and position(sim) == held_position
    name = f'pause-{number:02}.png'
    sim.canvas.image.save(output / name)

    release.clear()
    reviewed.clear()
    start_resume = perf_counter()
    resume = session.resume(task_id=agent.task_id, checkpoint_id=point['checkpoint_id'])
    requested = perf_counter()
    assert resume['accepted'] and sim.state == 'paused' and agent.visual.phase == 'checking', resume
    await asyncio.wait_for(reviewed.wait(), 2)
    assert position(sim) == held_position
    approved = perf_counter()
    release.set()
    while sim.telemetry()['seconds'] == frozen_clock:
        await asyncio.sleep(.005)
    first_motion = perf_counter()
    assert sim.telemetry()['seconds'] > frozen_clock and not sim.fault
    assert sim.index == number - 1 and sim.elapsed > held_position[1]
    print(f'Stroke {number}: paused {held_ms:.2f} ms at {held_position[1]:.2f} ms, '
          f'resumed at {sim.elapsed:.2f} ms', flush=True)
    return dict(stroke=number, png=name, stroke_ms=held_position[1],
                checkpoint_id=point['checkpoint_id'], resume_phase=resume['phase'],
                robot=held_position[2], first_observed_resume_ms=sim.elapsed,
                pause_call_ms=round((stopped-start)*1000, 3),
                stationary_ms=round(held_ms, 3),
                resume_call_ms=round((requested-start_resume)*1000, 3),
                waiting_for_visual_ms=round((approved-requested)*1000, 3),
                approval_to_observed_motion_ms=round((first_motion-approved)*1000, 3))


async def interrupted(output):
    agent = Agent(backend_factory=Ros2Piper)
    sim = agent.sim
    sim.teaching = False
    sim.speed = SPEED
    session = Session(None, agent=agent)
    events = session.subscribe(asyncio.Queue())
    records = []
    reviewed, release = asyncio.Event(), asyncio.Event()
    release.set()

    async def inspect(strokes, index, elapsed, frame):
        assert (index, elapsed) == (sim.index, sim.elapsed)
        assert frame.tobytes() == sim.canvas.image.tobytes()
        reviewed.set()
        await release.wait()
        return await visual_fixture.inspect(strokes, index, elapsed, frame)

    try:
        with patch.object(visual, 'inspect', inspect):
            session.command('start')
            while sim.state != 'completed':
                await asyncio.sleep(.01)
                assert not sim.fault, sim.fault
                if len(records) == len(STROKES):
                    continue
                target = STROKES[len(records)]
                assert sim.index < target, f'Missed interrupt on stroke {target}'
                if (sim.index + 1 == target and sim.state == 'drawing' and sim.force > 0.02
                        and .05 < sim.elapsed / sim.strokes[sim.index]['ms'][-1] < .95):
                    records.append(await interrupt(session, output, reviewed, release))
            assert len(records) == len(STROKES)
            messages = [events.get_nowait() for _ in range(events.qsize())]
            assert sum(e['type'] == 'drawing_completed' for e in messages) == 1
            ids = [e['stroke_id'] for e in messages if e['type'] == 'stroke_completed']
            return *final_state(agent, ids, output / 'resumed.png'), records
    finally:
        release.set()
        await session.close()


async def main(output):
    output.mkdir(parents=True, exist_ok=True)
    continuous, before = baseline(output)
    print('Baseline completed', flush=True)
    with patch.object(dialog, 'available', return_value=False):
        async with aio_timeout(240):
            resumed, after, records = await interrupted(output)
    changed = sum(ImageChops.difference(continuous, resumed).histogram()[1:])
    assert changed == 0
    for key in ('robot', 'stroke_ids', 'pixel_sha256'):
        assert before[key] == after[key], key
    report = dict(title='圆窗小屋', backend='ros2', transport='ros2 + MuJoCo PiPER',
                  visual='controlled offline approval',
                  session_speed=SPEED, timing='Local synchronous calls exclude network, voice and input queue',
                  interruptions=records, continuous=before, resumed=after,
                  different_pixels=changed, identical_final_telemetry=True)
    (output / 'summary.json').write_text(json.dumps(report, indent=2, ensure_ascii=False,
                                                     allow_nan=False) + '\n')
    print('PASS', after['pixel_sha256'], after['robot']['contact_samples'], flush=True)


def start_node():
    env = dict(os.environ)
    env['ROS_DOMAIN_ID'] = '89'
    node_env = dict(env)
    log = (Path('/tmp') / 'inksteps_piper_sim_pause.log').open('w')
    proc = subprocess.Popen(
        [shutil.which('ros2'), 'run', 'inksteps_piper_sim', 'piper_sim_node'],
        cwd=ROOT, env=node_env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    return proc, log


if __name__ == '__main__':
    os.environ['ROS_DOMAIN_ID'] = '89'
    node, log = start_node()
    try:
        import time
        time.sleep(1.5)
        assert node.poll() is None, Path(log.name).read_text()[-2000:]
        asyncio.run(main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / '.run' / 'pause-check-ros2'))
    finally:
        if node.poll() is None:
            try:
                os.killpg(node.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                node.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(node.pid, signal.SIGKILL)
        log.close()
