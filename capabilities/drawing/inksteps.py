import asyncio
import io
import json
import os
from pathlib import Path

from PIL import Image
from settings import config

ROOT = Path(__file__).resolve().parents[3] / 'ink-steps/版本/看图落笔12'


def sample():
    return json.loads((ROOT/'results/blind/69880a4f306d.json').read_text())['trace']


def prepare(data):
    try:
        with Image.open(io.BytesIO(data), formats=['PNG']) as image:
            if max(image.size) > 5000:
                raise ValueError()
            rgba = image.convert('RGBA')
            gray = Image.new('L', image.size, 255)
            gray.paste(rgba.convert('L'), mask=rgba.getchannel('A'))
            if gray.getextrema()[0] > 200:
                raise ValueError()
            buf = io.BytesIO()
            gray.save(buf, 'PNG')
            return buf.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError, SyntaxError) as exc:
        raise ValueError('请上传最长边不超过 5000 像素、有清晰黑线的 PNG。') from exc


def interpreter():
    if config.inksteps.python:
        return Path(config.inksteps.python).expanduser().absolute()
    candidates = []
    if os.getenv('CONDA_DEFAULT_ENV')=='inksteps' and os.getenv('CONDA_PREFIX'):
        candidates.append(Path(os.environ['CONDA_PREFIX'])/'bin/python')
    registry = Path.home()/'.conda/environments.txt'
    if registry.is_file():
        candidates.extend(Path(p)/'bin/python' for p in registry.read_text().splitlines()
                          if p.endswith('/envs/inksteps'))
    candidates.extend((Path.home()/'.local/share/inksteps').glob('cpu-*/bin/python3.12'))
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    raise FileNotFoundError('请在 .env 中将 INK_PYTHON 指向装有 InkSteps 依赖的 Python')


class Engine:
    def __init__(self):
        self.proc = None
        self.lock = asyncio.Lock()

    async def start(self):
        if self.proc and self.proc.returncode is None:
            return
        py = interpreter()
        self.proc = await asyncio.create_subprocess_exec(
            str(py), '-B', 'src/infer.py', cwd=ROOT,
            env={'PATH':os.defpath, 'HOME':'/tmp', 'MODEL':'base',
                 'OMP_NUM_THREADS':str(config.inksteps.threads),'OPENBLAS_NUM_THREADS':'1'},
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=32<<20)

    async def run(self, data):
        async with self.lock:
            try:
                async with asyncio.timeout(config.inksteps.timeout):
                    await self.start()
                    self.proc.stdin.write(len(data).to_bytes(4,'big') + data)
                    await self.proc.stdin.drain()
                    trace = json.loads(await self.proc.stdout.readline())['trace']
                    if not trace:
                        raise ValueError('没有找到笔画')
                    return trace
            except BaseException:
                await self.close()
                raise

    async def close(self):
        if self.proc and self.proc.returncode is None:
            self.proc.kill()
            await self.proc.wait()
        self.proc = None


async def request_worker(data=b''):
    from settings import SOCKET
    async with asyncio.timeout(config.inksteps.timeout+10 if data else 2):
        reader, writer = await asyncio.open_unix_connection(SOCKET)
        try:
            writer.write(len(data).to_bytes(4,'big') + data)
            await writer.drain()
            result = json.loads(await reader.read())
            if 'error' in result:
                raise RuntimeError(result['error'])
            return result
        finally:
            writer.close()
            await writer.wait_closed()
