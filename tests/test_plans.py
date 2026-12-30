import asyncio
import unittest

from capabilities.drawing.plans import Plans


class TestPlans(unittest.IsolatedAsyncioTestCase):
    async def test_shared_and_cached(self):
        calls = []
        async def infer(data):
            calls.append(data)
            await asyncio.sleep(.02)
            return {'trace':[1,2]}
        cache = Plans(infer, capacity=1)
        first, second = await asyncio.gather(cache.get(b'a'), cache.get(b'a'))
        self.assertEqual(calls,[b'a'])
        self.assertEqual(first[0],second[0])
        self.assertEqual(first[1],'miss')
        self.assertEqual(second[1],'shared')
        self.assertEqual(await cache.get(b'a'),(first[0],'hit'))
        await cache.get(b'b')
        self.assertNotIn(first[0],cache.traces)
        await cache.get(b'a')
        self.assertEqual(calls,[b'a',b'b',b'a'])

    async def test_error_retriable(self):
        async def failed(data):
            raise RuntimeError('bad')
        cache = Plans(failed)
        with self.assertRaises(RuntimeError):
            await cache.get(b'png')
        self.assertFalse(cache.pending)
        self.assertFalse(cache.traces)

    async def test_fresh_recomputes(self):
        calls = []
        async def infer(data):
            calls.append(data)
            return {'trace': [1]}
        cache = Plans(infer)
        first, status = await cache.get(b'a')
        self.assertEqual(status, 'miss')
        second, status = await cache.get(b'a')
        self.assertEqual((second, status), (first, 'hit'))
        fresh, status = await cache.get(b'a', fresh=True)
        self.assertEqual(status, 'miss')
        self.assertNotEqual(fresh, first)
        self.assertEqual(calls, [b'a', b'a'])
        self.assertIn(fresh, cache.images)
        self.assertNotIn(first, cache.images)
