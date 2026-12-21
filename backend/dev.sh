#!/usr/bin/env bash
set -euo pipefail
if [ "$#" -eq 0 ]; then
  cat <<'HELP'
Usage: bash dev.sh <action> [arguments]
  install [--refresh-lock]         Install locked dependencies in .venv
  start | restart [local|test] [--show-model-requests (local only)]
  stop | status | logs            Manage the service or inspect .runtime/
  test <pytest selectors>         Run selected tests without stopping
  verify | clean                  Run all tests or clean outputs while stopped
Configuration: .env.local (default) or .env.test. Copy .env.example to get started.
HELP
  exit 0
fi
source "$(dirname "${BASH_SOURCE[0]}")/scripts/common.sh"
action="$1"
shift
case "$action" in
  install|start|restart|stop|verify|clean) exec bash "$SERVICE_ROOT/$action.sh" "$@" ;;
  test)
    [ "$#" -gt 0 ] || { echo "Specify a pytest selection." >&2; exit 2; }
    cd "$SERVICE_ROOT"
    require_python
    exec "$VENV_PYTHON" -m pytest "$@" ;;
  status|logs)
    [ "$#" -eq 0 ] || { echo "Unexpected arguments for $action." >&2; exit 2; }
    [ ! -L "$RUNTIME_DIR" ] || { echo "Refusing symlink runtime directory." >&2; exit 1; }
    if [ "$action" = logs ]; then show_logs; else show_status; fi ;;
  *) echo "Unsupported action. Run bash dev.sh for help." >&2; exit 2 ;;
esac
