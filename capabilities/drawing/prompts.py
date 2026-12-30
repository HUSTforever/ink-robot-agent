"""Persistent exact cache from normalized prompts to validated Sketches.

Only user-visible sketch data is stored; ink plans, traces and credentials
never enter this cache.
"""
from collections import OrderedDict
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile

from capabilities.drawing.sketch import Sketch

SCHEMA_VERSION = 'sketch-v2'


def normalize(text: str) -> str:
    """Trim surrounding whitespace and collapse runs of whitespace."""
    return ' '.join(text.split())


def _default_path() -> Path:
    # Import lazily so importing this module has no config side effects and
    # cannot form an import cycle with settings.
    import settings

    return Path(settings.RUN) / 'prompts.json'


class PromptCache:
    """LRU-bounded persistent cache keyed by prompt, model, skill and version."""

    def __init__(self, path=None, *, capacity=64, version=SCHEMA_VERSION):
        self.path = Path(path) if path is not None else _default_path()
        self.capacity = capacity
        self.version = version
        self.entries = OrderedDict()
        self._load()

    def key(self, text: str, model: str, skill: str | None = None) -> str:
        payload = [self.version, normalize(text), model, skill or '']
        return sha256(json.dumps(payload).encode('utf-8')).hexdigest()

    def get(self, text: str, model: str, skill: str | None = None) -> Sketch | None:
        prompt = normalize(text)
        if not prompt:
            return None
        cache_key = self.key(prompt, model, skill)
        entry = self.entries.get(cache_key)
        if entry is None:
            return None
        self.entries.move_to_end(cache_key)
        try:
            # Rebuild instead of returning the stored dict/model so callers
            # cannot mutate objects held by the cache.
            return Sketch.model_validate(entry['sketch'])
        except Exception:
            self.entries.pop(cache_key, None)
            return None

    def put(self, text: str, model: str, sketch: Sketch,
            skill: str | None = None) -> None:
        prompt = normalize(text)
        if not prompt:
            return None
        if not isinstance(sketch, Sketch):
            sketch = Sketch.model_validate(sketch)
        cache_key = self.key(prompt, model, skill)
        if self.capacity <= 0:
            self.entries.pop(cache_key, None)
            return None
        self.entries[cache_key] = {
            'prompt': prompt,
            'model': model,
            'skill': skill,
            'sketch': sketch.model_dump(include={'title', 'shapes'}),
        }
        self.entries.move_to_end(cache_key)
        while len(self.entries) > self.capacity:
            self.entries.popitem(last=False)
        try:
            self._save()
        except OSError:
            # Persistence is best-effort; the in-memory cache still works.
            pass

    def clear(self) -> None:
        self.entries.clear()
        try:
            self._save()
        except OSError:
            pass

    def _load(self) -> None:
        self.entries.clear()
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except Exception:
            return
        if not isinstance(data, dict) or data.get('version') != self.version:
            return
        raw_entries = data.get('entries')
        if not isinstance(raw_entries, dict):
            return
        for cache_key, value in raw_entries.items():
            if not isinstance(cache_key, str) or not isinstance(value, dict):
                continue
            prompt = value.get('prompt')
            model = value.get('model')
            skill = value.get('skill')
            if not isinstance(prompt, str) or not normalize(prompt):
                continue
            if not isinstance(model, str):
                continue
            if skill is not None and not isinstance(skill, str):
                continue
            try:
                sketch = Sketch.model_validate(value.get('sketch'))
            except Exception:
                continue
            self.entries[cache_key] = {
                'prompt': normalize(prompt),
                'model': model,
                'skill': skill,
                'sketch': sketch.model_dump(include={'title', 'shapes'}),
            }
            self.entries.move_to_end(cache_key)
        while len(self.entries) > max(self.capacity, 0):
            self.entries.popitem(last=False)

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {'version': self.version, 'entries': self.entries}
        fd, tmp_name = tempfile.mkstemp(
            dir=self.path.parent, prefix=f'.{self.path.name}.', suffix='.tmp')
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as file:
                fd = -1
                json.dump(data, file, ensure_ascii=False, separators=(',', ':'))
                file.flush()
                os.fsync(file.fileno())
            os.replace(tmp_name, self.path)
        except BaseException:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
