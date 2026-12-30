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
        self.images = {}
        self.pending = {}

    async def get(self, png, *, fresh=False):
        digest = sha256(png).digest()
        if not fresh and digest in self.ids:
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

    def discard(self, key):
        """Do not reuse an invalid trace, or remove a newer plan for the same image."""
        png = self.images.pop(key, None)
        self.traces.pop(key, None)
        if png is not None:
            digest = sha256(png).digest()
            if self.ids.get(digest) == key:
                del self.ids[digest]

    async def _compute(self, digest, png):
        try:
            trace = (await self.infer(png))['trace']
            if not trace:
                raise ValueError('没有找到笔画')
            old = self.ids.pop(digest, None)
            if old is not None:
                self.traces.pop(old, None)
                self.images.pop(old, None)
            if len(self.ids) >= self.capacity:
                old = self.ids.pop(next(iter(self.ids)))
                self.traces.pop(old, None)
                self.images.pop(old, None)
            key = uuid4().hex
            self.ids[digest] = key
            self.traces[key] = trace
            self.images[key] = png
            return key
        finally:
            del self.pending[digest]
