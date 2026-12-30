"""Anthropic-style Agent Skills loaded from skills/<name>/SKILL.md.

Only name/description/metadata are indexed up front. The Markdown body and the
optional runtime extension (agent.yaml: triggers, tools, pause policy) are read
lazily when the skill is activated or inspected by the active runtime.
"""
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from settings import ROOT

NAME = re.compile(r'^[a-z0-9]+(?:-[a-z0-9]+)*$')
FRONTMATTER = re.compile(r'\A---\s*\n(.*?)\n---\s*(?:\n(.*))?\Z', re.S)


class SkillTool(BaseModel):
    model_config = ConfigDict(extra='forbid')

    name: str = Field(pattern=r'^[a-z][a-z0-9_]{1,31}$')
    description: str
    action: str
    parameters: dict = Field(default_factory=lambda: {'type': 'object', 'properties': {}})


class SkillRuntime(BaseModel):
    """Runtime extensions that the Anthropic prompt format does not describe."""

    model_config = ConfigDict(extra='forbid')

    pause_at: Literal['none', 'group'] = 'none'
    auto_start: bool = False
    turns: list[str] = Field(default_factory=list)
    local: dict[str, str] = Field(default_factory=dict)
    tools: list[SkillTool] = Field(default_factory=list)
    feedback: str = ''
    completed: str = ''

    @field_validator('local')
    @classmethod
    def check_local(cls, value):
        for name in value:
            if not re.fullmatch(r'[a-z][a-z0-9_]{1,31}', name):
                raise ValueError('invalid local action name')
        return value


class Skill:
    def __init__(self, root, frontmatter):
        self.root = Path(root)
        self.name = frontmatter['name']
        self.description = frontmatter['description']
        self.license = str(frontmatter.get('license') or '')
        self.allowed_tools = _string_list(frontmatter.get('allowed-tools'))
        self.metadata = {str(k): str(v) for k, v in (frontmatter.get('metadata') or {}).items()}
        self._body = None
        self._runtime = None
        self._loaded = False

    @property
    def title(self):
        return self.metadata.get('title') or self.name

    @property
    def triggers(self):
        return _phrases(self.metadata.get('triggers'))

    @property
    def exits(self):
        return _phrases(self.metadata.get('exits'))

    @property
    def body(self):
        if self._body is None:
            match = FRONTMATTER.match((self.root/'SKILL.md').read_text())
            self._body = (match.group(2) if match else '') or ''
        return self._body

    @property
    def loaded(self):
        """SKILL.md body and agent.yaml were explicitly loaded by activation."""
        return self._loaded

    @property
    def pause_at(self):
        return self.runtime().pause_at

    @property
    def auto_start(self):
        return self.runtime().auto_start

    @property
    def turns(self):
        return self.runtime().turns

    @property
    def local(self):
        return self.runtime().local

    @property
    def feedback(self):
        return self.runtime().feedback

    @property
    def completed(self):
        return self.runtime().completed

    def runtime(self):
        if self._runtime is None:
            path = self.root/'agent.yaml'
            data = yaml.safe_load(path.read_text()) if path.is_file() else {}
            self._runtime = SkillRuntime.model_validate(data or {})
        return self._runtime

    def load(self):
        self.body
        runtime = self.runtime()
        self._loaded = True
        return runtime

    @property
    def tools(self):
        return self.runtime().tools

    def has_tool(self, name):
        return any(tool.name == name for tool in self.tools)

    def tool(self, name):
        return next((tool for tool in self.tools if tool.name == name), None)

    def schema(self):
        return [dict(type='function', function=dict(
            name=tool.name, description=tool.description, parameters=tool.parameters))
            for tool in self.tools]


def _string_list(value):
    if value is None:
        return []
    if isinstance(value, str):
        return [part for part in re.split(r'[\s,]+', value) if part]
    if isinstance(value, list) and all(isinstance(part, str) for part in value):
        return list(value)
    raise ValueError('allowed-tools must be a string or list of strings')


def _phrases(value):
    return [part.strip() for part in re.split(r'[,，、|]', value or '') if part.strip()]


def _read(path):
    match = FRONTMATTER.match(path.read_text())
    if not match:
        raise ValueError(f'{path} 缺少 --- YAML frontmatter')
    frontmatter = yaml.safe_load(match.group(1)) or {}
    if not isinstance(frontmatter, dict):
        raise ValueError(f'{path} frontmatter 必须是对象')
    name = frontmatter.get('name')
    description = frontmatter.get('description')
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError(f'{path} 的 name 需为小写字母、数字和连字符，最长 64 个字符')
    if not isinstance(description, str) or not description.strip() or len(description) > 1024:
        raise ValueError(f'{path} 需要 1 到 1024 个字符的 description')
    metadata = frontmatter.get('metadata')
    if metadata is not None and not isinstance(metadata, dict):
        raise ValueError(f'{path} 的 metadata 必须是键值对象')
    return frontmatter


def load(root=None):
    root = Path(root or ROOT/'skills')
    packs = {}
    for path in sorted(root.glob('*/SKILL.md')):
        frontmatter = _read(path)
        skill = Skill(path.parent, frontmatter)
        if skill.name in packs:
            raise ValueError(f'duplicate skill {skill.name}')
        packs[skill.name] = skill
    return packs


SKILLS = load()


def all():
    return list(SKILLS.values())


def get(name):
    return SKILLS.get(name)


def by_name(name):
    name = (name or '').strip()
    if name in SKILLS:
        return SKILLS[name]
    return next((skill for skill in SKILLS.values() if skill.title == name), None)


def _matches(text, phrases):
    text = text.strip().rstrip('。！？!?.，, ')
    for phrase in phrases:
        pattern = (r'(?:我们|来|进入|开启|切换到|开始|用)?' + re.escape(phrase)
                   + r'(?:吧|啊|呀|啦|了)?')
        if re.fullmatch(pattern, text):
            return True
    return False


def match(text):
    """Return a skill activation/exit action from a local phrase."""
    for skill in SKILLS.values():
        if _matches(text, skill.exits):
            return 'skill:off'
    for skill in SKILLS.values():
        if _matches(text, skill.triggers):
            return 'skill:' + skill.name
    return None
