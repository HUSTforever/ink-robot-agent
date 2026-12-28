#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")"
unset PYTHONHOME PYTHONPATH
checksum=../ink-steps/交接资料/CPU环境.sha256
read -r digest _ < "$checksum"
runtime="$HOME/.local/share/inksteps/cpu-${digest:0:16}"
py="$runtime/bin/python3.12"
if ! cmp -s "$checksum" "$runtime/.release" || [[ ! -x "$py" ]]; then
  echo '请先按 ink-steps 原版 README 运行一键复现.sh 安装配套 CPU 环境。' >&2
  exit 1
fi
if [[ ! -x .venv/bin/python ]]; then "$py" -B -m venv .venv; fi
if ! .venv/bin/python -c 'import sys; sys.exit(sys.base_prefix != sys.argv[1])' "$runtime"; then
  echo 'Agent 虚拟环境版本不匹配，请移走旧 .venv 后重新启动。' >&2
  exit 1
fi
if ! .venv/bin/python -c 'import fastapi, uvicorn, yaml, dotenv, httpx, websockets, PIL' 2>/dev/null; then
  .venv/bin/python -m pip install -r requirements.txt
fi
if [ ! -e .env ]; then install -m 600 .env.example .env; fi
case "${1:-}" in
  restart|start) exec .venv/bin/python manage.py "$@" ;;
  *) exec .venv/bin/python manage.py start "$@" ;;
esac
