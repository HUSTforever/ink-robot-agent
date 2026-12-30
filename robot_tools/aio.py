"""Small asyncio compatibility helpers for Python 3.10 (ROS 2 Humble) and 3.11+."""
import asyncio
from contextlib import asynccontextmanager

if hasattr(asyncio, 'timeout'):
    timeout = asyncio.timeout
else:  # pragma: no cover - exercised on Python 3.10 / ROS 2 Humble
    @asynccontextmanager
    async def timeout(delay):
        """Minimal backport of asyncio.timeout(delay) for Python 3.10."""
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError('timeout() must be used from a task')
        expired = False

        def expire():
            nonlocal expired
            expired = True
            task.cancel()

        handle = None if delay is None else asyncio.get_running_loop().call_later(delay, expire)
        try:
            yield
        except asyncio.CancelledError:
            if expired:
                raise TimeoutError from None
            raise
        finally:
            if handle is not None:
                handle.cancel()
