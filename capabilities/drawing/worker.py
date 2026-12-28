"""Executed only in the V12 sandbox with the bundled interpreter."""
import io
import json
import os
import sys

sys.path.insert(0, '/app/src')
from infer import Robot
from PIL import Image
import torch

robot = Robot()
# Policy.__init__ sets two threads, overriding OMP_NUM_THREADS.
torch.set_num_threads(int(os.environ['OMP_NUM_THREADS']))
while size := sys.stdin.buffer.read(4):
    data = sys.stdin.buffer.read(int.from_bytes(size, 'big'))
    with Image.open(io.BytesIO(data), formats=['PNG']) as image:
        trace = robot.run(image)['trace']
    print(json.dumps({'trace':trace},ensure_ascii=False),flush=True)
