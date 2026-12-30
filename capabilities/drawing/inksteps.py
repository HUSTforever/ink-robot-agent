import asyncio
import io
import json
import os
from pathlib import Path

from PIL import Image
from settings import config
from robot_tools.aio import timeout as aio_timeout

ROOT = Path(__file__).resolve().parents[3] / 'ink-steps/版本/看图落笔12'


def sample():
    return json.loads((ROOT/'results/blind/69880a4f306d.json').read_text())['trace']


def sample_png():
    path = ROOT/'blind/69880a4f306d.png'
    return path.read_bytes() if path.is_file() else None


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
    """Match the runtime marker checked by the original 一键复现.sh."""
    checksum = (ROOT.parents[1]/'交接资料/CPU环境.sha256').read_bytes()
    digest = checksum.decode().split()[0]
    runtime = Path.home()/'.local/share/inksteps'/f'cpu-{digest[:16]}'
    marker = runtime/'.release'
    py = runtime/'bin/python3.12'
    if not marker.is_file() or marker.read_bytes()!=checksum or not os.access(py,os.X_OK):
        raise RuntimeError('CPU 环境缺失或版本不匹配，请按 ink-steps README 运行一键复现.sh')
    return py


def sandbox():
    """Keep the V12 stdin protocol and isolate the model from the Agent."""
    py = interpreter()
    lib = py.parents[1]/'lib'
    return [
        '/usr/bin/bwrap', '--unshare-net', '--unshare-pid', '--die-with-parent',
        '--clearenv', '--ro-bind', '/usr', '/usr', '--symlink', 'usr/lib', '/lib',
        '--symlink', 'usr/lib64', '/lib64', '--symlink', 'usr/bin', '/bin',
        '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp',
        '--ro-bind', lib, lib, '--ro-bind', py, py,
        '--ro-bind', ROOT/'src', '/app/src', '--ro-bind', ROOT/'weights', '/app/weights',
        '--ro-bind', Path(__file__).with_name('worker.py'), '/app/worker.py',
        '--chdir', '/app', '--setenv', 'OPENBLAS_NUM_THREADS', '1',
        '--setenv', 'OMP_NUM_THREADS', str(config.inksteps.threads),
        '--setenv', 'HOME', '/tmp', '--setenv', 'LC_ALL', 'C.UTF-8',
        '--setenv', 'MODEL', 'base', py, '-X', 'faulthandler', '-B', '-s', 'worker.py',
    ]


class Engine:
    def __init__(self):
        self.proc = None
        self.lock = asyncio.Lock()

    async def start(self):
        if self.proc and self.proc.returncode is None:
            return
        self.proc = await asyncio.create_subprocess_exec(
            *sandbox(), cwd=ROOT, env={'PATH':os.defpath},
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=32<<20)

    async def run(self, data):
        async with self.lock:
            try:
                async with aio_timeout(config.inksteps.timeout):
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
            # Close the pipe so a surviving sandbox child also sees EOF.
            self.proc.stdin.close()
            self.proc.kill()
            await self.proc.wait()
        self.proc = None


async def request_worker(data=b''):
    from settings import SOCKET
    async with aio_timeout(config.inksteps.timeout+10 if data else 2):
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
