#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then python3 -m venv .venv; fi
if ! .venv/bin/python -c 'import fastapi, uvicorn, yaml, dotenv, httpx, websockets, PIL' 2>/dev/null; then
  .venv/bin/python -m pip install -r requirements.txt
fi
if [ ! -e .env ]; then install -m 600 .env.example .env; fi
case "${1:-}" in
  restart|start) exec .venv/bin/python manage.py "$@" ;;
  *) exec .venv/bin/python manage.py start "$@" ;;
esac
