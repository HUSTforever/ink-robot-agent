import json
from hashlib import sha256
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

from pydantic import SecretStr

from capabilities.drawing.prompts import SCHEMA_VERSION, PromptCache, normalize
from capabilities.drawing.sketch import Sketch
import settings


def make_sketch(title='测试', shapes=None):
    return Sketch(title=title, shapes=shapes or [[50, 50, 20], [120, 120, 180, 180]])


class TestPromptCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'nested' / 'prompts.json'

    def test_normalize(self):
        self.assertEqual(normalize('  画 一只\n\t小猫  '), '画 一只 小猫')
        self.assertEqual(normalize('画 一只 小猫'), normalize('画 一只\n小猫'))
        # Whitespace collapsing must not merge distinct modifiers.
        self.assertNotEqual(normalize('画 一只 小猫'), normalize('画一只小猫'))
        self.assertEqual(normalize(' \n\t '), '')

    def test_put_get_and_normalization(self):
        cache = PromptCache(self.path)
        self.assertIsNone(cache.get('画一只小猫', 'model-a'))
        original = make_sketch('小猫')
        cache.put('  画 一只   小猫\n', 'model-a', original)
        # Whitespace differences normalize to the same prompt, but different
        # wording must not collide.
        self.assertIsNone(cache.get('画一只小猫', 'model-a'))
        hit = cache.get('\t画  一只 小猫  ', 'model-a')
        self.assertIsInstance(hit, Sketch)
        self.assertEqual(hit, original)
        self.assertIsNot(hit, original)
        hit.title = '被修改'
        hit.shapes[0][0] = 99
        self.assertEqual(cache.get('画 一只 小猫', 'model-a'), original)

    def test_key_formula_and_dimensions_do_not_collide(self):
        cache = PromptCache(self.path)
        expected = sha256(json.dumps(
            [SCHEMA_VERSION, '画 一只 小猫', 'model-a', '']).encode('utf-8')).hexdigest()
        self.assertEqual(cache.key('  画 一只\n小猫 ', 'model-a'), expected)
        sketch = make_sketch()
        cache.put('画一只小猫', 'model-a', sketch)
        self.assertIsNotNone(cache.get('画一只小猫', 'model-a'))
        self.assertIsNone(cache.get('画一只小猫', 'model-b'))
        self.assertIsNone(cache.get('画一只小猫', 'model-a', skill='剪纸'))
        # None and '' are both the "no skill" slot in the key contract.
        self.assertIsNotNone(cache.get('画一只小猫', 'model-a', skill=''))
        cache.put('画一只小猫', 'model-a', make_sketch('剪纸猫'), skill='剪纸')
        self.assertEqual(
            cache.get('画一只小猫', 'model-a', skill='剪纸').title, '剪纸猫')
        other_version = PromptCache(
            Path(self.tmp.name) / 'v2.json', version='sketch-other')
        self.assertIsNone(other_version.get('画一只小猫', 'model-a'))
        self.assertNotEqual(
            cache.key('画一只小猫', 'model-a'),
            other_version.key('画一只小猫', 'model-a'))

    def test_persists_across_instances(self):
        cache = PromptCache(self.path)
        cache.put('画 小猫', 'model-a', make_sketch('小猫'), skill='简笔画')
        self.assertTrue(self.path.exists())
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        data = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(data['version'], SCHEMA_VERSION)
        entry = next(iter(data['entries'].values()))
        self.assertEqual(entry['prompt'], '画 小猫')
        self.assertEqual(entry['model'], 'model-a')
        self.assertEqual(entry['skill'], '简笔画')
        self.assertEqual(set(entry), {'prompt', 'model', 'skill', 'sketch'})
        self.assertEqual(set(entry['sketch']), {'title', 'shapes'})

        reloaded = PromptCache(self.path)
        self.assertEqual(
            reloaded.get('  画\n小猫 ', 'model-a', skill='简笔画'), make_sketch('小猫'))

    def test_capacity_eviction_and_lru_order(self):
        cache = PromptCache(self.path, capacity=2)
        cache.put('一', 'm', make_sketch('一'))
        cache.put('二', 'm', make_sketch('二'))
        self.assertIsNotNone(cache.get('一', 'm'))  # refresh oldest
        cache.put('三', 'm', make_sketch('三'))
        self.assertIsNone(cache.get('二', 'm'))
        self.assertIsNotNone(cache.get('一', 'm'))
        self.assertIsNotNone(cache.get('三', 'm'))
        self.assertEqual(len(cache.entries), 2)

        # Capacity also applies when loading an existing file.
        full_path = Path(self.tmp.name) / 'full.json'
        full = PromptCache(full_path, capacity=3)
        for name in ('甲', '乙', '丙'):
            full.put(name, 'm', make_sketch(name))
        smaller = PromptCache(full_path, capacity=2)
        self.assertEqual(len(smaller.entries), 2)
        self.assertIsNone(smaller.get('甲', 'm'))
        self.assertIsNotNone(smaller.get('乙', 'm'))
        self.assertIsNotNone(smaller.get('丙', 'm'))

    def test_corrupt_and_incompatible_files_degrade(self):
        missing = self.path.parent / 'missing.json'
        self.assertIsNone(PromptCache(missing).get('画小猫', 'm'))

        bad_json = Path(self.tmp.name) / 'bad.json'
        bad_json.write_text('{not json', encoding='utf-8')
        cache = PromptCache(bad_json)
        self.assertEqual(cache.entries, {})
        cache.put('画小猫', 'm', make_sketch('小猫'))
        self.assertIsNotNone(PromptCache(bad_json).get('画小猫', 'm'))

        wrong_version = Path(self.tmp.name) / 'wrong.json'
        wrong_version.write_text(json.dumps({
            'version': 'old-version',
            'entries': {},
        }), encoding='utf-8')
        self.assertEqual(PromptCache(wrong_version).entries, {})

        # Mixed valid and invalid entries: only valid sketches survive.
        probe = PromptCache(Path(self.tmp.name) / 'probe.json')
        good_key = probe.key('好条目', 'm')
        bad_sketch_key = probe.key('坏图形', 'm')
        bad_shape_key = probe.key('坏形状', 'm')
        not_dict_key = probe.key('不是对象', 'm')
        mixed = {
            'version': SCHEMA_VERSION,
            'entries': {
                good_key: {
                    'prompt': '好条目', 'model': 'm', 'skill': None,
                    'sketch': make_sketch('好').model_dump(),
                },
                bad_sketch_key: {
                    'prompt': '坏图形', 'model': 'm', 'skill': None,
                    'sketch': {'title': '坏', 'shapes': [[1, 2]]},
                },
                bad_shape_key: {
                    'prompt': '坏形状', 'model': 'm', 'skill': None,
                    'sketch': {'title': '坏', 'shapes': [[0, 0, 99]]},
                },
                not_dict_key: 'invalid',
            },
        }
        mixed_path = Path(self.tmp.name) / 'mixed.json'
        mixed_path.write_text(json.dumps(mixed), encoding='utf-8')
        recovered = PromptCache(mixed_path)
        self.assertEqual(len(recovered.entries), 1)
        self.assertEqual(recovered.get('  好条目 ', 'm'), make_sketch('好'))
        self.assertIsNone(recovered.get('坏图形', 'm'))
        self.assertIsNone(recovered.get('坏形状', 'm'))
        self.assertIsNone(recovered.get('不是对象', 'm'))

    def test_empty_text_is_not_cached(self):
        cache = PromptCache(self.path)
        cache.put('', 'm', make_sketch())
        cache.put('  \n\t ', 'm', make_sketch())
        self.assertIsNone(cache.get('', 'm'))
        self.assertIsNone(cache.get(' \n ', 'm'))
        self.assertEqual(cache.entries, {})
        self.assertFalse(self.path.exists())

    def test_clear(self):
        cache = PromptCache(self.path)
        cache.put('画小猫', 'm', make_sketch())
        cache.clear()
        self.assertIsNone(cache.get('画小猫', 'm'))
        self.assertEqual(cache.entries, {})
        self.assertIsNone(PromptCache(self.path).get('画小猫', 'm'))
        data = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(data, {'version': SCHEMA_VERSION, 'entries': {}})

    def test_only_prompt_model_skill_and_sketch_are_persisted(self):
        sentinel = 'sk-test-secret-do-not-write'
        old_key = settings.config.key
        settings.config.key = SecretStr(sentinel)
        self.addCleanup(setattr, settings.config, 'key', old_key)
        cache = PromptCache(self.path)
        shape = make_sketch('秘密')
        cache.put('画一个秘密', 'model-a', shape, skill='简笔画')
        raw = self.path.read_text(encoding='utf-8')
        self.assertNotIn(sentinel, raw)
        data = json.loads(raw)
        entry = next(iter(data['entries'].values()))
        forbidden = {'points', 'ms', 'trace', 'key', 'api_key', 'secret'}
        self.assertEqual(set(entry), {'prompt', 'model', 'skill', 'sketch'})
        self.assertEqual(set(entry['sketch']), {'title', 'shapes'})
        self.assertFalse(forbidden & set(entry))
        self.assertFalse(forbidden & set(entry['sketch']))

    def test_default_path_uses_settings_run(self):
        with mock.patch.object(settings, 'RUN', Path(self.tmp.name) / 'run'):
            cache = PromptCache()
            self.assertEqual(cache.path, Path(self.tmp.name) / 'run' / 'prompts.json')
            cache.put('画小猫', 'm', make_sketch())
            self.assertTrue(cache.path.exists())


if __name__ == '__main__':
    unittest.main()
