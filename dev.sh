#!/usr/bin/env bash
set -euo pipefail
if [ "$#" -eq 0 ]; then
  cat <<'HELP'
Usage: bash dev.sh <update|start|restart|status|stop> [local] [--show-model-requests]
  update [local]                        Sync local config and locked dependencies without starting services
  start | restart [local]               Start or restart backend and test-host in background (local only)
  status | stop                         Check or safely stop managed backend and test-host
Test-host ports: test-host/.env.local (defaults 15001 -> 15002). Backend secrets stay in backend/.env.local.
HELP
  exit 0
fi
[ "$(uname -s)" = Linux ] || { echo "Use .\dev.ps1 on Windows." >&2; exit 1; }
REPO_ROOT="$(cd "$(dirname "$0")" && pwd -P)"
ENGINE="$REPO_ROOT/scripts/template_dev.py"
[ ! -L "$REPO_ROOT/scripts" ] && [ ! -L "$ENGINE" ] && [ -f "$ENGINE" ] || { echo "Missing or unsafe helper: $ENGINE" >&2; exit 1; }
PYTHON_BIN=python3.13
command -v "$PYTHON_BIN" >/dev/null 2>&1 || PYTHON_BIN=python3
command -v "$PYTHON_BIN" >/dev/null 2>&1 || { echo "Required tool is missing: python3.13." >&2; exit 1; }
exec "$PYTHON_BIN" -I -B -X utf8 "$ENGINE" "$@"
