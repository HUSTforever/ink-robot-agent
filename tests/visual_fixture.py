"""Model stand-in for tests that exercise the real group and skill boundaries."""
from providers.visual import Verdict


async def inspect(strokes, index, elapsed, frame):
    return Verdict(action='finish' if index == len(strokes) else 'draw_group', observation='一致')


def approve(agent):
    assert agent.visual.phase == 'checking'
    action = 'finish' if agent.sim.index == len(agent.sim.strokes) else 'draw_group'
    agent.visual.apply(Verdict(action=action, observation='一致'))


def complete(agent):
    events = []
    while agent.sim.state != 'completed':
        if agent.sim.state != 'drawing':
            approve(agent)
        if agent.sim.state == 'drawing':
            events.extend(agent.advance(100000))
    return events
