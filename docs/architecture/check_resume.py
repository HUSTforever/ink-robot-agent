"""Offline Agent regression. No network, physical device or live visual model."""
import sys
from pathlib import Path
from hashlib import sha256
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.agent import Agent
from hardware.mujoco.backend import Piper
from providers.visual import Verdict
from robot_tools.interrupt import interrupt_action

def draw(interrupt):
    agent = Agent(backend_factory=Piper)
    sim = agent.sim
    agent.command('start')
    events, pauses = [], []
    for _ in range(20000):
        assert not sim.fault, sim.fault
        if sim.state == 'completed':
            break
        if agent.visual.phase == 'checking':
            action = 'finish' if sim.index == len(sim.strokes) else 'draw_group'
            agent.visual.apply(Verdict(action=action, observation='离线测试替身'))
        if sim.state == 'drawing':
            events.extend(agent.advance(20))
            if (interrupt and sim.index in (0, 9, 19) and sim.index not in pauses
                    and sim.force > .02 and sim.elapsed > 0 and sim.state == 'drawing'):
                agent.command(interrupt_action('暂停', visual=True))
                assert sim.state == 'paused'
                before = sim.telemetry(), sim.index, sim.elapsed, sim.canvas.image.tobytes()
                assert not list(agent.advance(1500))
                assert before == (sim.telemetry(), sim.index, sim.elapsed, sim.canvas.image.tobytes())
                pauses.append(sim.index)
                agent.command('resume')
                assert agent.visual.phase == 'checking'
    assert sim.state == 'completed' and agent.visual.phase == 'verified'
    assert pauses == ([0,9,19] if interrupt else [])
    ids = [e['stroke_id'] for e in events if e['type']=='stroke_completed']
    assert ids == list(range(1,21))
    assert sim.force == 0 and sim.motion is None
    frame = sim.canvas.image.tobytes()
    print('strokes',len(ids),'paused at',[p+1 for p in pauses],'samples',sim.samples,
          'final frame',sha256(frame).hexdigest(),flush=True)
    return frame, sim.samples, sim.telemetry()

if __name__ == '__main__':
    baseline = draw(False)
    resumed = draw(True)
    assert baseline == resumed
    print('PASS: final frames, contact counts and telemetry match')
