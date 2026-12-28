"""Single-user InkSteps service over a private local Unix socket."""
import asyncio
import json
import logging
import signal
import time

from capabilities.drawing.inksteps import Engine
from settings import config, SOCKET

options = config.inksteps


class Worker:
    def __init__(self):
        self.engine = Engine()
        self.last = time.monotonic()
        self.lock = asyncio.Lock()
        self.failures = 0
        self.retry = 0
        self.wanted = options.preload

    def failed(self):
        self.failures += 1
        self.retry = time.monotonic() + min(60, 2 ** min(6, self.failures))
        self.wanted = options.auto_restart

    async def maintain(self):
        async with self.lock:
            now = time.monotonic()
            proc = self.engine.proc
            if proc and proc.returncode is not None:
                logging.warning('推理进程退出，退出码 %s',proc.returncode)
                await self.engine.close()
                self.failed()
            if options.idle_seconds and now-self.last >= options.idle_seconds:
                self.wanted = False
                await self.engine.close()
            elif self.wanted and not self.engine.proc and now >= self.retry:
                try:
                    await self.engine.start()
                except Exception:
                    logging.exception('无法启动 InkSteps')
                    self.failed()

    async def handle(self, reader, writer):
        try:
            async with asyncio.timeout(10):
                size = int.from_bytes(await reader.readexactly(4),'big')
                if size > 32<<20:
                    raise ValueError('图片过大')
                png = await reader.readexactly(size)
            if size == 0:
                proc = self.engine.proc
                reply = dict(pid=proc.pid if proc and proc.returncode is None else None,
                             busy=self.lock.locked(), restarting=self.wanted and not proc)
            else:
                async with self.lock:
                    try:
                        trace = await self.engine.run(png)
                        self.wanted = True
                        self.failures = 0
                        reply = dict(trace=trace)
                    except Exception:
                        logging.exception('推理失败')
                        self.failed()
                        reply = dict(error='推理失败，请检查画稿或查看 .run/ink.log')
                    finally:
                        self.last = time.monotonic()
            writer.write(json.dumps(reply,ensure_ascii=False).encode())
            await writer.drain()
        except (ConnectionError,asyncio.IncompleteReadError,TimeoutError):
            pass
        finally:
            writer.close()


async def main():
    stop = asyncio.Event()
    for sig in (signal.SIGTERM,signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig,stop.set)
    worker = Worker()
    SOCKET.unlink(missing_ok=True)
    try:
        await worker.maintain()
        async with await asyncio.start_unix_server(worker.handle,path=SOCKET):
            while not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(),1)
                except TimeoutError:
                    await worker.maintain()
    finally:
        SOCKET.unlink(missing_ok=True)
        await worker.engine.close()


if __name__ == '__main__':
    asyncio.run(main())
