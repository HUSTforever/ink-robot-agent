"""PYTHONPATH=. .venv/bin/python tests/benchmark.py 2 6"""
import asyncio
import sys
from time import perf_counter
from capabilities.drawing.inksteps import Engine, ROOT, prepare
from settings import config


async def benchmark(values):
    files = sorted((ROOT/'blind').glob('*.png'), key=lambda f: (not f.name.startswith('69880'), f.name))
    baseline = {}
    for threads in values:
        config.inksteps.threads = threads
        engine = Engine()
        try:
            for f in [files[0], *files]:
                data = prepare(f.read_bytes())
                start = perf_counter()
                trace = await engine.run(data)
                elapsed = perf_counter()-start
                ref = baseline.setdefault(f.name,trace)
                fields = {k for a,b in zip(trace,ref) for k in a.keys()|b.keys() if a.get(k)!=b.get(k)}
                if len(trace)!=len(ref):
                    fields.add('length')
                print(threads,f.stem,round(elapsed,3),len(trace),sorted(fields),flush=True)
        finally:
            await engine.close()


asyncio.run(benchmark(list(map(int,sys.argv[1:])) or [2,6]))
