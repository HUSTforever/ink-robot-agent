"""Offline diagnostic. Run from robot-agent with .venv/bin/python. No model or hardware."""
import json
import sys
from pathlib import Path
from itertools import groupby
from PIL import ImageChops, ImageFilter, ImageDraw, Image

project = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(project))
results = project.parent / 'ink-steps/版本/看图落笔12/results'
from robot_tools.canvas import Canvas, reference
from robot_tools.player import Simulator

def excess(a, b):
    diff = ImageChops.subtract(b.filter(ImageFilter.MinFilter(5)), a)
    return sum(diff.histogram()[129:])

def probe(trace):
    sim = Simulator(trace)
    sim.canvas = Canvas()
    sim.control('start')
    clean, omissions, extra = [], [], []
    while sim.index < len(trace):
        first = sim.index
        while sim.state == 'drawing':
            sim.advance(20)
        end = sim.index
        assert end > first
        expected = reference(trace, end, 0)
        actual = sim.canvas.image
        clean.append((excess(expected, actual), excess(actual, expected)))
        marked = actual.copy()
        ImageDraw.Draw(marked).line((12,12,347,347), fill=0, width=4)
        extra.append(excess(marked, expected))
        for i in range(first, end):
            reduced = trace[:i] + trace[i+1:end]
            missing = reference(reduced, len(reduced), 0)
            omissions.append(excess(expected, missing))
        if end < len(trace):
            sim.control('resume')
    return clean, omissions, extra

if __name__ == '__main__':
    paths = sorted((results / 'blind').glob('*.json'))
    if '--holdout' in sys.argv:
        paths = [results/'gpu'/(item['key']+'.json') for item in
                 json.loads((results/'paired.json').read_text()) if item['version']=='v12']
    if not paths:
        sys.exit('Missing V12 blind results')
    clean, omissions, extra = [], [], []
    for path in paths:
        trace = json.loads(path.read_text())['trace']
        groups = [list(g) for _, g in groupby(trace, key=lambda s:s['group'])]
        c, m, e = probe(trace)
        print(path.stem, 'strokes',len(trace),'groups',len(groups),'multi_instance',
              sum(len({s['instance'] for s in g}) > 1 for g in groups),
              'zero_missing_signal_indices_0based',[i for i,v in enumerate(m) if not v])
        clean.extend(c)
        omissions.extend(m)
        extra.extend(e)
    print('clean groups',len(clean),'max missing/extra',*map(max,zip(*clean)))
    print('extra line groups',len(extra),'min extra',min(extra))
    for threshold in (0,5,20,50):
        print('missing pixels >',threshold, sum(v>threshold for v in omissions),'/',len(omissions))
    folder = project / '.run/piper'
    for plan, img in [('plan','board'),('cat','cat'),('cat','extra')]:
        if (folder/f'{plan}.json').exists() and (folder/f'{img}.png').exists():
            rows = json.loads((folder/f'{plan}.json').read_text())['strokes']
            a = reference(rows,len(rows),0)
            b = Image.open(folder/f'{img}.png').convert('L')
            print('saved', img, 'missing/extra',excess(a,b), excess(b,a))
