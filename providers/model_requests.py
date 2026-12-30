"""Per-request model deadlines and anonymous usage metrics."""
import asyncio
from datetime import datetime, timezone
import json
import logging
import os
from time import monotonic

import httpx

import settings
from robot_tools.aio import timeout as aio_timeout


def _tokens(data, field):
    value = data.get(field) if isinstance(data, dict) else None
    return value if type(value) is int and value >= 0 else None


def _record(stage, start, limit, usage, outcome):
    details = usage.get('completion_tokens_details') if isinstance(usage, dict) else None
    record = dict(timestamp=datetime.now(timezone.utc).isoformat(), stage=stage,
                  elapsed_ms=round((monotonic() - start) * 1000), timeout_s=limit,
                  outcome=outcome,
                  prompt_tokens=_tokens(usage, 'prompt_tokens'),
                  completion_tokens=_tokens(usage, 'completion_tokens'),
                  reasoning_tokens=_tokens(details, 'reasoning_tokens'))
    try:
        settings.RUN.mkdir(mode=0o700, exist_ok=True)
        path = settings.RUN / 'model-requests.jsonl'
        with open(path, 'a', encoding='utf-8', opener=lambda p, flags: os.open(p, flags, 0o600)) as log:
            log.write(json.dumps(record) + '\n')
    except OSError as exc:
        logging.warning('Cannot write model request metrics (%s)', type(exc).__name__)


async def request(url, headers, proxy, payload, stage):
    model = settings.config.model
    limit = {'chat': model.timeout, 'visual': model.visual_timeout, 'narration': 2.5}[stage]
    start = monotonic()
    usage = None
    outcome = 'failed'
    try:
        async with aio_timeout(limit):
            async with httpx.AsyncClient(timeout=limit, trust_env=False, proxy=proxy) as client:
                response = await client.post(url, headers=headers, json=payload)
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict):
                    raise ValueError('模型返回格式错误')
                usage = data.get('usage')
                message = data['choices'][0]['message']
                if not isinstance(message, dict):
                    raise ValueError('模型返回格式错误')
        outcome = 'success'
        return message
    except asyncio.CancelledError:
        outcome = 'cancelled'
        raise
    finally:
        _record(stage, start, limit, usage, outcome)
