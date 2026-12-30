"""Deterministic board playback. No motor I/O occurs in this simulator."""
from bisect import bisect_right
from math import isfinite


def point_at(stroke, elapsed):
    """Linear interpolation in logical board units on a validated InkSteps stroke."""
    times, points = stroke['ms'], stroke['points']
    if elapsed <= 0:
        return tuple(points[0])
    if elapsed >= times[-1]:
        return tuple(points[-1])
    i = bisect_right(times, elapsed)
    fraction = (elapsed - times[i-1]) / (times[i] - times[i-1])
    return tuple(a + (b-a) * fraction for a, b in zip(points[i-1], points[i]))


class Simulator:
    def __init__(self, strokes):
        self.strokes = strokes
        self.index = self.elapsed = 0
        self.state = 'ready'
        self.single = False
        self.canvas = None
        self.speed = 1
        self.teaching = False

    def control(self, action):
        if action == 'pause' and self.state == 'drawing':
            self.state = 'paused'
        elif action == 'resume' and self.state == 'paused':
            self.state = 'drawing'
        elif action == 'cancel' and self.state in ('ready', 'paused', 'drawing'):
            self.single = False
            self.state = 'cancelled'
        elif action in ('faster', 'slower'):
            self.speed = max(.25, min(4, self.speed * (2 if action == 'faster' else .5)))
        elif action in ('teach', 'auto'):
            self.single = False
            self.teaching = action == 'teach'
            if action == 'auto' and self.state == 'paused':
                self.state = 'drawing'
        elif action in ('start', 'stroke', 'step', 'finish'):
            if action == 'start' and self.state in ('drawing', 'paused'):
                return
            self.single = action == 'stroke'
            # One stroke overrides only the next boundary, preserving the lesson mode.
            if action in ('step', 'finish'):
                self.teaching = action == 'step'
            if self.state == 'completed' and action == 'finish':
                return
            if self.state in ('ready', 'completed', 'cancelled'):
                self.index = self.elapsed = 0
            self.state = 'drawing'

    def advance(self, ms):
        events = []
        if self.state != 'drawing':
            return events
        if not isfinite(ms) or ms < 0:
            raise ValueError('播放时间异常')
        start = self.elapsed
        self.elapsed += ms * self.speed
        while self.index < len(self.strokes):
            stroke = self.strokes[self.index]
            if self.canvas is not None:
                self.canvas.ink(stroke, start, min(self.elapsed, stroke['ms'][-1]))
                start = 0
            if self.elapsed < stroke['ms'][-1]:
                break
            self.elapsed -= stroke['ms'][-1]
            self.index += 1
            events.append('stroke_completed')
            done = self.index == len(self.strokes)
            group_end = done or self.strokes[self.index]['group'] != stroke['group']
            if group_end:
                events.append('group_completed')
            if self.single or done or ((self.teaching or self.canvas is not None) and group_end):
                self.single = False
                self.elapsed = 0
                if self.canvas is not None:
                    self.state = 'paused'
                    break
                self.state = 'completed' if done else 'paused'
                if done:
                    events.append('drawing_completed')
                break
        return events
