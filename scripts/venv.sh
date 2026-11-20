#!/usr/bin/env bash
# Per-host virtual environment: development and execution run on different
# machines, so each host keeps its own interpreter and installed packages.
#
#   scripts/venv.sh init        create .venv_<host> and install dependencies
#   scripts/venv.sh run CMD...  run CMD with the venv on PATH, src/ on PYTHONPATH
#   scripts/venv.sh python ...  run the venv's python
#   scripts/venv.sh path        print the environment directory
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOST="$(hostname | tr -d '\n' | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9-' '-')"
ENV_DIR="$ROOT/.venv_$HOST"
PYTHON="$ENV_DIR/bin/python"

usage() {
  sed -n '2,7p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2
  exit 2
}

init() {
  if command -v uv >/dev/null 2>&1; then
    (cd "$ROOT" && UV_PROJECT_ENVIRONMENT=".venv_$HOST" uv sync)
    return
  fi
  if [ ! -x "$PYTHON" ]; then
    python3 -m venv "$ENV_DIR"
  fi
  "$PYTHON" -m pip install --quiet --upgrade pip
  (cd "$ROOT" && "$PYTHON" -m pip install --quiet -e . pytest pytest-asyncio)
}

case "${1:-}" in
  init) init ;;
  run)
    shift
    [ "$#" -gt 0 ] || usage
    cd "$ROOT"
    PATH="$ENV_DIR/bin:$PATH" PYTHONPATH="$ROOT/src" "$@"
    ;;
  python)
    shift
    exec "$PYTHON" "$@"
    ;;
  path) printf '%s\n' "$ENV_DIR" ;;
  *) usage ;;
esac
