#!/usr/bin/env bash
# One entry point for every command. Extra arguments are appended to the target.
#
#   ./start.sh daemon                 mind daemon          (terminal A)
#   ./start.sh daemon --restart       mind daemon --restart (stop it, then run it)
#   ./start.sh daemon --stop          mind daemon --stop
#   ./start.sh chat                   mind                (terminal B)
#   ./start.sh voice                  mind-audio session
#   ./start.sh calibrate --yes        mind-audio calibrate --yes
#   ./start.sh audio compare --out D  mind-audio compare --out D
#   ./start.sh audio devices          mind-audio devices
#   ./start.sh status                 mind status
#   ./start.sh test -q                python -m pytest -q
#   ./setup.sh                        one-time: deps, models, mind.toml
#
#   --config PATH may be given before the target.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="$ROOT/scripts/venv.sh"

usage() {
  sed -n '2,15p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

CONFIG=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --config)
      [ "$#" -ge 2 ] || { echo "--config needs a path" >&2; exit 2; }
      CONFIG="$2"; shift 2 ;;
    --config=*) CONFIG="${1#*=}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) break ;;
  esac
done

TARGET="${1:-}"
[ -n "$TARGET" ] || { usage >&2; exit 2; }
shift

if [ ! -x "$VENV" ]; then
  echo "missing scripts/venv.sh" >&2
  exit 1
fi
ENV_DIR="$("$VENV" path)"
if [ ! -x "$ENV_DIR/bin/python" ]; then
  echo "== creating $ENV_DIR"
  "$VENV" init
fi

# macOS ships bash 3.2, where set -u rejects an empty "${ARR[@]}"; expand
# through the +alternate form instead.
CONFIG_ARGS=()
[ -n "$CONFIG" ] && CONFIG_ARGS=(--config "$CONFIG")

mind() {
  local sub="$1"; shift
  "$VENV" run python -m mind ${CONFIG_ARGS[@]+"${CONFIG_ARGS[@]}"} "$sub" "$@"
}

mind_chat() {
  "$VENV" run python -m mind ${CONFIG_ARGS[@]+"${CONFIG_ARGS[@]}"} "$@"
}

mind_audio() {
  local sub="$1"; shift
  "$VENV" run python -m mind.audio ${CONFIG_ARGS[@]+"${CONFIG_ARGS[@]}"} "$sub" "$@"
}

case "$TARGET" in
  daemon) mind daemon "$@" ;;
  chat|cli) mind_chat "$@" ;;
  voice|session) mind_audio session "$@" ;;
  calibrate) mind_audio calibrate "$@" ;;
  audio)
    [ "$#" -gt 0 ] || { echo "audio needs a subcommand: say, transcribe, listen, calibrate, compare, session, devices" >&2; exit 2; }
    sub="$1"; shift
    mind_audio "$sub" "$@" ;;
  status|sessions|tools|version) mind "$TARGET" "$@" ;;
  test) "$VENV" run python -m pytest "$@" ;;
  *)
    echo "unknown target: $TARGET (one-time setup: ./setup.sh)" >&2
    usage >&2
    exit 2 ;;
esac
