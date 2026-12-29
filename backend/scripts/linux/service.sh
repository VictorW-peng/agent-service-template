#!/usr/bin/env bash
# Linux process management for service.sh.
RUNTIME_DIR="${SERVICE_ROOT}/.runtime"
UV_CONFIG="${SERVICE_ROOT}/uv.toml"
VENV_PYTHON="${SERVICE_ROOT}/.venv/bin/python"
export UV_PROJECT_ENVIRONMENT="${SERVICE_ROOT}/.venv"
unset PYTHONPATH VIRTUAL_ENV

require_python() {
  test -x "${VENV_PYTHON}" || { echo "Run bash service.sh install first." >&2; return 1; }
}

# Use the build identity even when a deployment overrides the Nacos service name.
resolve_process_paths() {
  require_python || return 1
  local project_name
  project_name="$("$VENV_PYTHON" -I -B "$SERVICE_ROOT/scripts/service_identity.py")" || return 1
  PID_FILE="${RUNTIME_DIR}/${project_name}.pid"
  WAIT_FILE="${RUNTIME_DIR}/${project_name}.wait-seconds"
  PROCESS_LOG_FILE="${RUNTIME_DIR}/${project_name}.log"
}

set_process_paths() {
  resolve_process_paths
  check_process_records "${PID_FILE}" "${WAIT_FILE}"
}

show_logs() {
  resolve_process_paths
  [ -f "$PROCESS_LOG_FILE" ] && [ ! -L "$PROCESS_LOG_FILE" ] ||
    { echo "No regular log file: $PROCESS_LOG_FILE" >&2; exit 1; }
  exec tail -n 100 -f -- "$PROCESS_LOG_FILE"
}

show_status() {
  local pid
  local -a records=("$RUNTIME_DIR"/*.pid)
  if [ ! -e "${records[0]}" ]; then
    check_process_records
    echo "Service is not running."; exit 3
  fi
  set_process_paths
  pid="$(<"$PID_FILE")"
  process_alive "$pid" || { echo "Stale process record. Run stop." >&2; exit 1; }
  managed_process "$pid" || { echo "PID identity mismatch." >&2; exit 1; }
  report_readiness "$pid"
}

service_ready() {
  if [ "$2" = production ]; then
    (cd "$SERVICE_ROOT" && APP_ENV=production PYTHON_DOTENV_DISABLED=1 "$VENV_PYTHON" -m scripts.listener --check-health "$1")
    return
  fi
  [[ "$(curl -q --noproxy '*' -s --max-time 1 -o /dev/null -w '%{http_code}' -- "$1")" = 200 ]]
}

report_readiness() {
  local pid="$1" entry env_name='' listener='' url
  while IFS= read -r -d '' entry; do
    case "$entry" in
      APP_ENV=*) env_name="${entry#*=}" ;;
      AGENT_TEMPLATE_MANAGED_LISTENER=*) listener="${entry#*=}" ;;
    esac
  done < "/proc/$pid/environ"
  url="${listener#* }"
  [[ "$env_name" =~ ^(local|test|production)$ && "$url" =~ ^http://[^[:space:]/?#@]+:[0-9]+(/[A-Za-z0-9_-]+)+/health$ ]] ||
    { echo "Invalid listener record. Use restart." >&2; exit 1; }
  if service_ready "$url" "$env_name"; then
    echo "Service ready: PID $pid, $env_name, $url"
  else
    echo "Service running but not ready: PID $pid, $env_name, $url" >&2; exit 1
  fi
}

check_process_records() {
  local record
  for record in "${RUNTIME_DIR}"/*.pid "${RUNTIME_DIR}"/*.pid.next \
                "${RUNTIME_DIR}"/*.wait-seconds "${RUNTIME_DIR}"/*.wait-seconds.next \
                "${RUNTIME_DIR}"/windows/service*.json; do
    [ -e "${record}" ] || [ -L "${record}" ] || continue
    if [ -L "${record}" ] ||
       { [ "${record}" != "${1:-}" ] && [ "${record}" != "${2:-}" ]; } ||
       [ ! -f "${record}" ] ||
       ! [[ "$(<"${record}")" =~ ^[1-9][0-9]*$ ]]; then
      echo "Conflicting or invalid process record: ${record}. Use its original lifecycle entrypoint." >&2
      return 1
    fi
  done
}

compute_wait_seconds() {
  local raw="${1:-}" int_part frac_part extra=0 int_val first
  [[ "${raw}" =~ ^[0-9]+(\.[0-9]+)?$ ]] || return 1
  if [[ "${raw}" == *.* ]]; then
    int_part="${raw%%.*}"
    frac_part="${raw#*.}"
  else
    int_part="${raw}"
    frac_part=""
  fi
  while [[ "${int_part}" == 0?* ]]; do
    int_part="${int_part#0}"
  done
  while [[ "${frac_part}" == *0 ]]; do
    frac_part="${frac_part%0}"
  done
  if (( ${#int_part} > 2 )); then
    return 1
  fi
  int_val=$((10#${int_part}))
  if (( int_val < 1 )); then
    return 1
  fi
  if (( int_val > 60 )) || { (( int_val == 60 )) && [ -n "${frac_part}" ]; }; then
    return 1
  fi
  if [ -n "${frac_part}" ]; then
    first="${frac_part:0:1}"
    if [ "${frac_part}" = "5" ] || (( first < 5 )); then
      extra=1
    else
      extra=2
    fi
  fi
  echo $(( 2 * int_val + extra + 15 ))
}

write_wait_seconds() {
  [ ! -L "${WAIT_FILE}" ] && [ ! -L "${WAIT_FILE}.next" ] || { echo "Refusing linked wait-seconds file." >&2; exit 1; }
  printf '%s\n' "${WAIT_SECONDS}" > "${WAIT_FILE}.next"
  mv "${WAIT_FILE}.next" "${WAIT_FILE}"
}

read_wait_seconds() {
  local value
  if [ -L "${WAIT_FILE}" ]; then
    echo "Refusing linked wait-seconds file: ${WAIT_FILE}" >&2
    return 1
  fi
  if [ ! -e "${WAIT_FILE}" ]; then
    echo 45
    return 0
  fi
  if [ ! -f "${WAIT_FILE}" ]; then
    echo "Invalid wait-seconds record: ${WAIT_FILE}" >&2
    return 1
  fi
  value="$(<"${WAIT_FILE}")"
  if ! [[ "${value}" =~ ^[1-9][0-9]*$ ]]; then
    echo "Invalid wait-seconds record: ${WAIT_FILE}" >&2
    return 1
  fi
  echo "${value}"
}

lock_runtime() {
  command -v flock >/dev/null || { echo "flock is required." >&2; return 1; }
  test ! -L "${RUNTIME_DIR}" || { echo "Refusing symlink runtime directory." >&2; return 1; }
  mkdir -p "${RUNTIME_DIR}"
  test ! -L "${RUNTIME_DIR}/control.lock" || { echo "Refusing linked control lock." >&2; return 1; }
  exec 9>>"${RUNTIME_DIR}/control.lock"
  flock -n 9 || { echo "Another lifecycle operation is in progress." >&2; return 1; }
}

process_alive() {
  [[ "$1" =~ ^[1-9][0-9]*$ ]] && { kill -0 "$1" 2>/dev/null || [ -d "/proc/$1" ]; }
}

managed_process() {
  local process_pid="$1"
  process_alive "${process_pid}" || return 1
  test -r "/proc/${process_pid}/environ" || return 1
  tr '\0' '\n' < "/proc/${process_pid}/environ" | grep -Fx "AGENT_TEMPLATE_MANAGED_ROOT=${SERVICE_ROOT}" >/dev/null || return 1
  test "$(ps -o sid= -p "${process_pid}" | tr -d '[:space:]')" = "${process_pid}"
}

require_stopped() {
  check_process_records
}

stop_service() {
  if [ ! -f "${PID_FILE}" ]; then
    rm -f -- "${WAIT_FILE}"
    echo "Agent service is not running."; return 0
  fi
  PROCESS_PID="$(<"${PID_FILE}")"
  [[ "${PROCESS_PID}" =~ ^[1-9][0-9]*$ ]] || { echo "Invalid PID file; refusing to stop." >&2; exit 1; }
  if ! process_alive "${PROCESS_PID}"; then
    rm -f -- "${PID_FILE}" "${WAIT_FILE}"
    echo "Removed stale Agent PID file."; return 0
  fi
  managed_process "${PROCESS_PID}" || { echo "PID identity mismatch; refusing to signal process." >&2; exit 1; }
  local wait_seconds elapsed=0
  wait_seconds="$(read_wait_seconds)" || exit 1
  # Signal the isolated session to let the Agent server pre-drain SSE streams.
  kill -TERM -- "-${PROCESS_PID}"
  while (( elapsed < wait_seconds )); do
    if ! kill -0 -- "-${PROCESS_PID}" 2>/dev/null; then
      rm -f -- "${PID_FILE}" "${WAIT_FILE}"
      echo "Agent service and its process group stopped."; return 0
    fi
    sleep 1
    elapsed=$((elapsed + 1))
  done
  if ! kill -0 -- "-${PROCESS_PID}" 2>/dev/null; then
    rm -f -- "${PID_FILE}" "${WAIT_FILE}"
    echo "Agent service and its process group stopped."; return 0
  fi
  echo "Process group still exists after ${wait_seconds} seconds; retained PID file for diagnosis." >&2
  exit 1
}

check_lock() {
  uv lock --check --offline --no-python-downloads
}

check_production() {
  local name version
  check_lock
  read -r name version < <("$VENV_PYTHON" -I -B "$SERVICE_ROOT/scripts/service_identity.py" --production)
  "$VENV_PYTHON" -m app.serve --check --expected-name "$name" --expected-version "$version"
}

needs_local_setup() {
  [[ -f "$SERVICE_ROOT/scripts/setup_local.py" &&
     ( -e "$SERVICE_ROOT/.git" || -e "$SERVICE_ROOT/../.git" ) &&
     ! -e "$SERVICE_ROOT/project-manifest.json" && ! -e "$SERVICE_ROOT/../project-manifest.json" &&
     ! -e "$SERVICE_ROOT/../../project-manifest.json" &&
     ( ! -f "$SERVICE_ROOT/.env.local" || ! -f "$SERVICE_ROOT/.env.test" ||
       ! -f "$SERVICE_ROOT/.env.production" || -e "$SERVICE_ROOT/.startup/setup-local.pending" ) ]]
}

run_local_setup() (
  if [[ -v FIRST_ADMIN_PASSWORD ]]; then
    echo "Remove task inputs before local setup." >&2; exit 1
  fi
  cd "$SERVICE_ROOT" || exit 1
  [[ ! -L scripts/setup_local.py && ! -L scripts ]] || { echo "Refusing linked setup script." >&2; exit 1; }
  local python=python3.13
  command -v "$python" >/dev/null || python=python3
  exec "$python" -I -B -X utf8 scripts/setup_local.py "$1"
)

prepare_start() {
  SERVER_ARGS=()
  if [[ "${1:-}" =~ ^(local|test|production)$ ]]; then
    [[ ! -v APP_ENV || "$APP_ENV" == "$1" ]] || usage_error
    APP_ENV="$1"; shift
  fi
  APP_ENV=${APP_ENV-local}
  [[ "$APP_ENV" =~ ^(local|test|production)$ ]] || usage_error
  if [ "$#" -eq 1 ] && [ "$1" = --show-model-requests ] && [ "$APP_ENV" = local ]; then
    SERVER_ARGS+=("$1")
  elif [ "$#" -ne 0 ]; then
    echo "Usage: bash service.sh $action [local|test|production] [--show-model-requests (local only)]" >&2; exit 2
  fi
  [ "$(uname -s)" = Linux ] || { echo "Lifecycle scripts require Linux." >&2; exit 1; }
  if [[ $action != restart && $APP_ENV == local && ! -v APP_ENV_FILE ]] && needs_local_setup; then
    run_local_setup launch || exit $?
  fi
  if [ "$action" = run ]; then
    prepare_workspace
    require_python
  else
    for cmd in setsid ps tr grep curl stat tail cat; do
      command -v "$cmd" >/dev/null || { echo "$cmd is required." >&2; exit 1; }
    done
    lock_runtime
    set_process_paths
    cd "${SERVICE_ROOT}"
  fi
  export APP_ENV
  if [ "$APP_ENV" = production ]; then
    check_production
  elif [ "$action" != start ]; then
    check_lock
  fi
  local shutdown_seconds=10
  mapfile -t LISTENER < <("${VENV_PYTHON}" -m scripts.listener "${SERVER_ARGS[@]}")
  if [ "${#LISTENER[@]}" -eq 4 ]; then
    shutdown_seconds="${LISTENER[3]}"
  elif [ "${#LISTENER[@]}" -ne 3 ]; then
    echo "Invalid listener configuration." >&2; exit 1
  fi
  WAIT_SECONDS="$(compute_wait_seconds "${shutdown_seconds}")" || { echo "Invalid listener configuration." >&2; exit 1; }
  SERVER_COMMAND=("$VENV_PYTHON" -u -m app.serve --host "${LISTENER[0]}" --port "${LISTENER[1]}" "${SERVER_ARGS[@]}")
}

start_service() {
  local pid offset listener="${LISTENER[0]} ${LISTENER[2]}"
  if [ -f "$PID_FILE" ]; then
    pid="$(<"$PID_FILE")"
    managed_process "$pid" || { echo "PID identity mismatch or stale record. Run bash service.sh stop." >&2; exit 1; }
    tr '\0' '\n' < "/proc/$pid/environ" | grep -Fx "APP_ENV=$APP_ENV" >/dev/null ||
      { echo "Use restart to switch environment." >&2; exit 1; }
    tr '\0' '\n' < "/proc/$pid/environ" | grep -Fx "AGENT_TEMPLATE_MANAGED_LISTENER=$listener" >/dev/null ||
      { echo "Use restart to switch listener or API prefix." >&2; exit 1; }
    report_readiness "$pid"
    return
  fi
  "${VENV_PYTHON}" -m scripts.listener --check-bind "${LISTENER[0]}" "${LISTENER[1]}"
  [ ! -L "$PROCESS_LOG_FILE" ] || { echo "Refusing linked log file." >&2; exit 1; }
  : >>"$PROCESS_LOG_FILE"
  offset=$(stat -c %s "$PROCESS_LOG_FILE")
  setsid env AGENT_TEMPLATE_MANAGED_ROOT="${SERVICE_ROOT}" AGENT_TEMPLATE_MANAGED_LISTENER="$listener" \
    "${SERVER_COMMAND[@]}" \
    >>"$PROCESS_LOG_FILE" 2>&1 < /dev/null 9>&- &
  pid="$!"
  printf '%s\n' "$pid" > "$PID_FILE.next"
  mv "$PID_FILE.next" "$PID_FILE"
  write_wait_seconds
  wait_for_start "$pid" "$offset" <"$PROCESS_LOG_FILE"
}

wait_for_start() {
  local pid="$1" offset="$2" deadline=$((SECONDS+90))
  # Keep a single read position. Each cat drains only newly appended bytes.
  tail -c "+$((offset+1))"
  while ((SECONDS < deadline)); do
    sleep 0.3
    cat
    managed_process "$pid" || break
    if service_ready "${LISTENER[2]}" "$APP_ENV"; then
      cat
      echo "Service ready: PID $pid, $APP_ENV, ${LISTENER[2]}"
      echo "Log: $PROCESS_LOG_FILE"
      echo "Running in background. Follow with bash service.sh logs. Stop with bash service.sh stop"
      return 0
    fi
  done
  cat
  echo "Startup failed. Inspect $PROCESS_LOG_FILE and run bash service.sh stop." >&2; exit 1
}
