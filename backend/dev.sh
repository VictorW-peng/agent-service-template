#!/usr/bin/env bash
set -euo pipefail
if [ "$#" -eq 0 ]; then
  cat <<'HELP'
Usage: bash dev.sh <action> [arguments]
  install [--refresh-lock]         Install locked dependencies in .venv
  run [local|test]                Run in foreground (Ctrl+C stops the service)
  start | restart [local|test]    Start or restart in background
    Append --show-model-requests to run, start or restart for local debugging only
  stop | status                   Manage the background service
  logs                            Follow the service log in .runtime/ (Ctrl+C exits)
  test <pytest selectors>         Run selected tests without stopping
  build [local|test|production]    Archive the workspace in dist/ (default: production)
  verify | clean                  Run all tests or clean outputs while stopped
Configuration: .env.local (default) or .env.test. Copy .env.example to get started.
HELP
  exit 0
fi
SERVICE_ROOT="$(cd "$(dirname "$0")" && pwd -P)"
source "$SERVICE_ROOT/scripts/linux/service.sh"
source "$SERVICE_ROOT/scripts/linux/project.sh"

usage_error() {
  echo "Invalid arguments. Run bash dev.sh for help." >&2
  exit 2
}

action=$1
shift
case "$action" in
  run|start|restart)
    prepare_start "$@"
    if [ "$action" != start ]; then
      uv lock --check --offline --no-python-downloads
    fi
    if [ "$action" = run ]; then
      exec "${SERVER_COMMAND[@]}"
    fi
    if [ "$action" = restart ]; then
      stop_service
    fi
    start_service ;;
  stop)
    [ "$#" -eq 0 ] || usage_error
    [ "$(uname -s)" = Linux ] || { echo "Lifecycle scripts require Linux." >&2; exit 1; }
    lock_runtime
    set_process_paths
    stop_service ;;
  status|logs)
    [ "$#" -eq 0 ] || usage_error
    [ ! -L "$RUNTIME_DIR" ] || { echo "Refusing symlink runtime directory." >&2; exit 1; }
    if [ "$action" = logs ]; then show_logs; else show_status; fi ;;
  test)
    [ "$#" -gt 0 ] || usage_error
    cd "$SERVICE_ROOT"
    require_python
    exec "$VENV_PYTHON" -m pytest "$@" ;;
  install)
    [[ $# == 0 || ( $# == 1 && "$1" == --refresh-lock ) ]] || usage_error
    prepare_workspace
    install_dependencies "$@" ;;
  build)
    [[ $# == 0 || ( $# == 1 && "$1" =~ ^(local|test|production)$ ) ]] || usage_error
    prepare_workspace
    require_python
    "$VENV_PYTHON" scripts/build_artifact.py "${1:-production}" ;;
  verify)
    [ "$#" -eq 0 ] || usage_error
    prepare_workspace
    uv lock --check --offline
    require_python
    "$VENV_PYTHON" -m pytest -q ;;
  clean)
    [ "$#" -eq 0 ] || usage_error
    prepare_workspace
    clean_outputs ;;
  *) usage_error ;;
esac
