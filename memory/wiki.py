"""One local Markdown wiki per trusted server-selected identity."""
from collections import deque
from datetime import datetime
from itertools import islice
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock

# Sessions can share an identity, even across distinct Wiki instances.
_write_lock = Lock()


class Wiki:
    def __init__(self, identity, root=Path(__file__).parent / 'data'):
        if not re.fullmatch(r'[\w-]{1,80}', identity):
            raise ValueError('无效档案 ID')
        self.root = Path(root).resolve() / identity

    def _path(self, name):
        path = self.root / name
        if (Path(name).is_absolute() or path.suffix != '.md' or
                '..' in Path(name).parts or self.root.is_symlink() or
                path.resolve() != path):
            raise ValueError('无效记忆路径')
        return path

    def read_wiki(self, rel_path):
        try:
            path = self._path(rel_path)
            if path.is_file():
                with path.open(encoding='utf8') as f:
                    return f.read(4096)
        except (OSError, ValueError, RuntimeError):
            pass
        return ''

    def _snippet(self, name, keyword):
        """Search beyond the preview limit and retain the actual matching text."""
        path = self._path(name)
        if not path.is_file():
            return ''
        previous = deque(maxlen=2)
        with path.open(encoding='utf8') as f:
            for line in f:
                pos = line.casefold().find(keyword)
                if pos >= 0:
                    start = max(0, pos - 100)
                    following = ''.join(islice(f, 2))
                    return (''.join(previous)[-120:] + line[start:start+360].rstrip()
                            + '\n' + following[:120]).strip()
                previous.append(line[-120:])
        return ''

    def search_wiki(self, keyword):
        hits = []
        keyword = keyword.strip().casefold()
        if not keyword or self.root.is_symlink():
            return ''
        for path in self.root.rglob('*.md'):
            name = str(path.relative_to(self.root))
            try:
                snippet = self._snippet(name, keyword)
            except (OSError, ValueError, RuntimeError):
                continue
            if snippet:
                hits.append(name + '\n' + snippet)
            if len(hits) == 5:
                break
        return '\n---\n'.join(hits)[:4096]

    def opening(self):
        return {key: '\n'.join(self.read_wiki(key+'.md').splitlines()[:limit])[:size]
                for key, limit, size in [('profile', 30, 2000), ('index', 20, 4096)]}

    def _write(self, name, text):
        path = self._path(name)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        temp = NamedTemporaryFile('w', dir=path.parent, encoding='utf8', delete=False)
        try:
            with temp:
                temp.write(text)
                temp.flush()
                os.fsync(temp.fileno())
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)

    def archive(self, report):
        if not re.fullmatch(r'[\w-]{1,80}', report['task_id']):
            raise ValueError('无效画作 ID')
        title = ' '.join(report['title'].split())[:80]
        date = datetime.now().isoformat(timespec='seconds')
        name = f"drawings/{report['task_id']}.md"
        mode = report['skill_title'] or ('逐组' if report['teaching'] else '连续')
        parts = '、'.join(item['label'] for item in report['outline'])
        with _write_lock:
            self._write(name, f"# {title}\n{date} · {mode} · {report['total']} 笔\n部件：{parts}\n")
            rows = [line for line in self.read_wiki('index.md').splitlines()
                    if not line.endswith(f']({name})')]
            label = title.translate(str.maketrans('[]\\', '［］＼'))
            self._write('index.md', '\n'.join([f'- {date} [{label}]({name})', *rows[:19]]) + '\n')

    def recent_answer(self):
        """Only expose titles to the local recall command, never wiki paths."""
        titles = re.findall(r'\[([^\]]+)\]\(drawings/[\w-]+\.md\)', self.opening()['index'])
        if not titles:
            return '这里还没有完成的画作。画完一幅后，我就能记住它啦。'
        return '上次画完的是「' + titles[0] + '」。' + (
            '之前还画过' + '、'.join(titles[1:5]) + '。' if len(titles) > 1 else '')


def is_recall(text):
    return bool(re.fullmatch(r'(?:我|我们)?(?:上次|最近|以前|之前)(?:我|我们)?(?:都)?画(?:过|了)?(?:什么|啥)(?:画)?[呀呢吗？?。！! ]*|(?:查看)?(?:历史画作|最近作品|作品记录)', text.strip()))
