"""Read a single task snapshot on the session's event loop, without advancing it."""
import base64
from copy import deepcopy
from datetime import datetime, timezone

from robot_tools.canvas import png_url, reference


def snapshot(agent, *, include_image=False, include_robot=False, include_plan=False):
    """Return JSON data. Optional payloads stay out of ordinary status queries.

    The active stroke is kept whole. Use index (completed strokes) and elapsed
    (milliseconds into this stroke) for its position, never as a motion command.
    """
    sim = agent.sim
    result = agent.snapshot()
    result['timestamp'] = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
    if include_robot:
        telemetry = getattr(sim, 'telemetry', None)
        robot = deepcopy(telemetry()) if telemetry else None
        if robot is not None:
            robot['units'] = dict(joints='rad', tcp='m', normal_n='N', peak_n='N', seconds='s')
        result['robot'] = robot
    if agent.planning:
        # The previous plan is still available for rollback, not part of this task.
        result.update(title=agent.planning, state='preparing', index=0, total=0, elapsed=0,
                      part=None, completed_part=None, group_id=None, outline=[], visual=None)
        if include_image:
            result['vision'] = dict(current_image=None, expected_image=None, target_image=None)
        if include_plan:
            result['plan'] = dict(current_stroke=None, remaining_strokes=[])
        return result
    if include_image:
        canvas = getattr(sim, 'canvas', None)
        target = agent.target
        expected = agent.visual.expected if agent.visual else sim.strokes
        result['vision'] = dict(
            current_image=png_url(canvas.image) if canvas is not None else None,
            expected_image=png_url(reference(expected, sim.index, sim.elapsed)),
            target_image='data:image/png;base64,' + base64.b64encode(target).decode('ascii')
            if target else None,
        )
    if include_plan:
        pending = deepcopy(sim.strokes[sim.index:])
        result['plan'] = dict(current_stroke=pending[0] if pending else None,
                              remaining_strokes=pending[1:])
    return result
