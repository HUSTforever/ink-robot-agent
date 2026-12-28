import os
from pathlib import Path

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
    name: str = 'deepseek-v4-flash'
    url: str = Field('https://api.deepseek.com/chat/completions', pattern=r'^https?://')
    timeout: float = Field(12, gt=0, le=600)


class Voice(Section):
    language: str = 'zh-CN'
    rate: float = Field(1, ge=.1, le=10)


class Robot(Section):
    speed: float = Field(1, ge=.25, le=4)
    teaching: bool = False


class Ink(Section):
    preload: bool = True
    idle_seconds: int = Field(600, ge=0)
    auto_restart: bool = True
    threads: int = Field(6, ge=1)
    timeout: int = Field(150, gt=0)
    python: str = ''


class Settings(Section):
    server: Server = Server()
    model: Model = Model()
    voice: Voice = Voice()
    robot: Robot = Robot()
    inksteps: Ink = Ink()
    key: SecretStr = SecretStr('')


def load(root=ROOT):
    data = yaml.safe_load((root/'config.yaml').read_text()) or {}
    env = {**dotenv_values(root/'.env', interpolate=False), **os.environ}
    for var, group, field in [('PORT','server','port'),('DEEPSEEK_MODEL','model','name'),
                              ('CHAT_URL','model','url'),('INK_PYTHON','inksteps','python')]:
        if env.get(var):
            data.setdefault(group,{})[field] = env[var]
    data['key'] = env.get('DEEPSEEK_API_KEY') or ''
    return Settings.model_validate(data)


config = load()
