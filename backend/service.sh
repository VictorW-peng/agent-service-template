#!/usr/bin/env bash
set -euo pipefail
if [ "$#" -eq 0 ]; then
  cat <<'HELP'
Usage: bash service.sh <action> [arguments]
  update [local]                 Sync missing configuration keys without starting the service
  setup [local]                         Configure an independent template checkout and install dependencies (no database)
  install [--refresh-lock]               Install development dependencies in .venv
  install production [--wheels DIR]      Install locked runtime dependencies only
  check | prepare | db-inspect | db-validate | db-migrate | db-prepare | admin-init <local|test|production> [--json]  Validate settings or prepare before startup
  run [local|test|production]            Run in foreground (Ctrl+C stops the service)
  start | restart [local|test|production] Start or restart in background
    Append --show-model-requests to run, start or restart for local debugging only
  stop | status                   Manage the background service
  logs                            Follow the service log in .runtime/ (Ctrl+C exits)
  test <pytest selectors>         Run selected tests without stopping
  verify | clean                  Run all tests or clean caches while stopped
Configuration: .env.local or .env.test. Production uses process inputs. APP_ENV_FILE selects one file.
Standalone checkouts sync local files on run/start local and prepare on first use.
HELP
  exit 0
fi
SERVICE_ROOT="$(cd "$(dirname "$0")" && pwd -P)"
source "$SERVICE_ROOT/scripts/linux/service.sh"
source "$SERVICE_ROOT/scripts/linux/project.sh"

usage_error() {
  echo "Invalid arguments. Run bash service.sh for help." >&2
  exit 2
}

action=$1
if [[ $action =~ ^(setup|update|install|run|start|restart)$ && ( -v DATABASE_MIGRATION_CREDENTIAL_FILE || -v FIRST_ADMIN_FILE || -v AGENT_MIGRATION_INPUT ) ]]; then
  echo "Remove task inputs before installation or service startup." >&2
  exit 1
fi
shift
case "$action" in
  setup|update)
    [[ ${APP_ENV-local} == local && ! -v APP_ENV_FILE && ( $# == 0 || ( $# == 1 && $1 == local ) ) ]] || usage_error
    run_local_setup "$action" ;;
  run|start|restart)
    prepare_start "$@"
    if [ "$action" = run ]; then
      exec "${SERVER_COMMAND[@]}"
    fi
    if [ "$action" = restart ]; then
      stop_service
    fi
    start_service ;;
  check|prepare|db-inspect|db-validate|db-migrate|db-prepare|admin-init)
    [[ $# -ge 1 && $# -le 2 && "$1" =~ ^(local|test|production)$ && ( $# == 1 || "$2" == --json ) ]] || usage_error
    cd "$SERVICE_ROOT"
    if [[ ! -x "$VENV_PYTHON" || -L .venv ]]; then
      if [[ $# == 2 ]]; then
        printf '{"protocol":1,"service":"agent","phase":"%s","environment":"%s","status":"blocked","code":"dependency","missing":[{"key":"python","reason":"missing","source":"venv","remedy":"install"}],"next":"install","databaseState":"unverified","adminState":"unknown","verified":[]}\n' "$action" "$1"
      else
        echo "Run bash service.sh install first." >&2
      fi
      exit 1
    fi
    exec "$VENV_PYTHON" -E -B -X utf8 -m app.startup "$action" "$@" ;;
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
    [[ $# == 0 || ( $# == 1 && ( $1 == --refresh-lock || $1 == production ) ) ||
       ( $# == 3 && $1 == production && $2 == --wheels && -d $3 ) ]] || usage_error
    if [ "$#" -eq 3 ]; then
      wheels="$(CDPATH= cd -- "$3" && pwd -P)"
      set -- production --wheels "$wheels"
    fi
    prepare_workspace
    install_dependencies "$@" ;;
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
