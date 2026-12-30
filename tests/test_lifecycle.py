import asyncio
import unittest
from ink_service import Worker, options


class Lifecycle(unittest.IsolatedAsyncioTestCase):
    async def test_unload_recover(self):
        w = Worker()
        orig = options.model_dump()
        try:
            options.idle_seconds = 20
            options.auto_restart = True
            w.wanted = True
            await w.maintain()
            first = w.engine.proc
            first.kill()
            # A surviving sandbox worker can still hold stdout until it sees EOF.
            first.stdin.close()
            await asyncio.wait_for(first.wait(), timeout=15)
            await w.maintain()
            self.assertTrue(w.wanted)
            self.assertIsNone(w.engine.proc)
            w.retry = 0
            await w.maintain()
            self.assertNotEqual(first.pid,w.engine.proc.pid)
            w.last -= 30
            await w.maintain()
            self.assertIsNone(w.engine.proc)
            await w.maintain()
            self.assertIsNone(w.engine.proc)
        finally:
            await w.engine.close()
            for k,v in orig.items():
                setattr(options,k,v)
