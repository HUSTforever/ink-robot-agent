"""Bounded per-process plan cache. Keys use the normalized image bytes."""
import asyncio
from hashlib import sha256
from uuid import uuid4


class Plans:
    def __init__(self, infer, capacity=12):
        self.infer = infer
        self.capacity = capacity
        self.traces = {}
        self.ids = {}
        self.pending = {}

    async def get(self, png):
        digest = sha256(png).digest()
        if digest in self.ids:
            key = self.ids.pop(digest)
            self.ids[digest] = key
            return key, 'hit'
        if digest in self.pending:
            task = self.pending[digest]
            status = 'shared'
        else:
            task = asyncio.create_task(self._compute(digest, png))
            self.pending[digest] = task
            status = 'miss'
        return await asyncio.shield(task), status

    async def _compute(self, digest, png):
        try:
            trace = (await self.infer(png))['trace']
            if not trace:
                raise ValueError('没有找到笔画')
            if len(self.ids) >= self.capacity:
                old = self.ids.pop(next(iter(self.ids)))
                del self.traces[old]
            key = uuid4().hex
            self.ids[digest] = key
            self.traces[key] = trace
            return key
        finally:
            del self.pending[digest]
