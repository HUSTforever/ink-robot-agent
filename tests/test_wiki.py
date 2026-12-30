from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from memory.wiki import Wiki


def report(task_id):
    return dict(task_id=str(task_id), title='小鱼', skill_title=None, teaching=False,
                total=3, outline=[dict(label='鱼鳍')], secret='不应归档')


class WikiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.wiki = Wiki('web-a', self.base)

    def test_isolation(self):
        with self.assertRaises(ValueError):
            Wiki('../oops', self.base)
        other = Wiki('web-ab', self.base)
        other.archive(report('private'))
        self.wiki.root.mkdir()
        (self.wiki.root / 'notes').symlink_to(other.root)
        (self.wiki.root / 'profile.md').symlink_to(other.root / 'index.md')
        for name in ('../web-ab/index.md', str(other.root / 'index.md'),
                     'notes/index.md', 'profile.md', 'notes/../profile.md'):
            self.assertEqual(self.wiki.read_wiki(name), '')
        self.assertEqual(self.wiki.search_wiki('小鱼'), '')
        with self.assertRaises(ValueError):
            self.wiki.archive(report('../oops'))
        (self.wiki.root / 'drawings').symlink_to(other.root / 'drawings')
        with self.assertRaises(ValueError):
            self.wiki.archive(report('private'))

    def test_archive_concurrent_and_retry(self):
        def archive(i):
            Wiki('web-a', self.base).archive(report(i))
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(archive, range(20)))
        index = self.wiki.opening()['index']
        self.assertEqual(len(index.splitlines()), 20)
        for i in range(20):
            self.assertIn(f'(drawings/{i}.md)', index)
        archive(8)
        archive(21)
        lines = self.wiki.opening()['index'].splitlines()
        self.assertEqual(len(lines), 20)
        self.assertIn('(drawings/21.md)', lines[0])
        self.assertIn('(drawings/8.md)', lines[1])
        detail = self.wiki.read_wiki('drawings/8.md')
        self.assertIn('鱼鳍', detail)
        self.assertNotIn('不应归档', detail)

    def test_atomic_overwrite(self):
        self.wiki.archive(report('first'))
        path = self.wiki.root / 'drawings'
        before = (path / 'first.md').read_bytes()
        with patch('memory.wiki.os.replace', side_effect=OSError):
            with self.assertRaises(OSError):
                self.wiki.archive(dict(report('first'), title='修改'))
        self.assertEqual((path / 'first.md').read_bytes(), before)
        self.assertEqual(list(path.iterdir()), [path / 'first.md'])

    def test_literal_search_and_opening_limits(self):
        notes = self.wiki.root / 'notes'
        notes.mkdir(parents=True)
        (notes / 'fish.md').write_text('x' * 5000 + '\n前文\nFish[1]\n后文\n', encoding='utf8')
        (notes / 'broken.md').write_bytes(b'\xff')
        (self.wiki.root / 'profile.md').write_text('档案\n' * 32, encoding='utf8')
        self.assertEqual(len(self.wiki.opening()['profile'].splitlines()), 30)
        self.assertEqual(self.wiki.search_wiki('.*'), '')
        self.assertIn('前文\nFish[1]\n后文', self.wiki.search_wiki('fish[1]'))
        for i in range(7):
            self.wiki.archive(report(i))
        self.assertEqual(self.wiki.search_wiki('鱼鳍').count('鱼鳍'), 5)
