import os
from typing import Literal
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, SecretStr

ROOT = Path(__file__).resolve().parent
RUN = ROOT/'.run'
SOCKET = RUN/'ink.sock'


class Section(BaseModel):
    model_config = ConfigDict(extra='forbid', hide_input_in_errors=True)


class Server(Section):
    port: int = Field(8765, ge=1, le=65535)


class Model(Section):
    # 默认每组由 trace 的 label/text 本地讲解；开启后才额外尝试云端/网关讲解。
    progress_feedback: bool = False
    name: str = 'deepseek-v4-flash'
    url: str = Field('https://api.deepseek.com/chat/completions', pattern=r'^https?://')
    timeout: float = Field(60, gt=0, le=600)
    visual_timeout: float = Field(30, gt=0, le=600)


class Voice(Section):
    language: str = 'zh-CN'
    rate: float = Field(1, ge=.1, le=10)


class Robot(Section):
    backend: Literal["simulator", "mujoco", "ros2", "piper_sdk_sim"] = "simulator"
    viewer: bool = False  # mujoco：打开可直接扰动的桌面三维窗口
    speed: float = Field(1, ge=.25, le=4)
    teaching: bool = False


class Ink(Section):
    preload: bool = True
    idle_seconds: int = Field(600, ge=0)
    auto_restart: bool = True
    threads: int = Field(8, ge=1, le=64)
    timeout: int = Field(150, gt=0)


class Memory(Section):
    enabled: bool = False
    allow_remote: bool = False
    profile: str = Field('default', pattern=r'^[a-zA-Z0-9_-]{1,48}$')


class Settings(Section):
    memory: Memory = Memory()
    server: Server = Server()
    model: Model = Model()
    voice: Voice = Voice()
    robot: Robot = Robot()
    inksteps: Ink = Ink()
    key: SecretStr = SecretStr('')


def _first(mapping, names, *, allow_empty=False):
    for name in names:
        if name in mapping:
            value = mapping[name]
            if value is None:
                continue
            if allow_empty or value != '':
                return value
    return None


def load(root=ROOT):
    data = yaml.safe_load((root/'config.yaml').read_text()) or {}
    dotenv = dotenv_values(root/'.env', interpolate=False)
    environ = dict(os.environ)
    overrides = [
        (('ROBOT_BACKEND',), 'robot', 'backend'),
        (('MUJOCO_VIEWER',), 'robot', 'viewer'),
        (('PORT',), 'server', 'port'),
        (('LLM_TIMEOUT',), 'model', 'timeout'),
        (('VISUAL_TIMEOUT',), 'model', 'visual_timeout'),
        (('LLM_MODEL', 'MODEL_NAME', 'DEEPSEEK_MODEL'), 'model', 'name'),
        (('LLM_URL', 'CHAT_URL', 'MODEL_URL'), 'model', 'url'),
    ]
    for names, group, field in overrides:
        # 进程环境变量优先于 .env；别名之间先查新名字再查旧名字。
        value = _first(environ, names)
        if value is None:
            value = _first(dotenv, names)
        if value is not None:
            data.setdefault(group, {})[field] = value
    key_names = ('LLM_API_KEY', 'MODEL_API_KEY')
    model_url = data.get('model', {}).get('url', Model().url)
    if urlsplit(model_url).hostname not in ('localhost', '127.0.0.1', '::1'):
        key_names += ('DEEPSEEK_API_KEY',)
    # 显式空环境变量（例如 LLM_API_KEY=）用于强制离线，覆盖 .env 中的旧变量。
    key = _first(environ, key_names, allow_empty=True)
    if key is None:
        key = _first(dotenv, key_names) or ''
    data['key'] = key
    return Settings.model_validate(data)


config = load()
