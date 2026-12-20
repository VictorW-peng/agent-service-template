#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/scripts/common.sh"
if [ "$#" -gt 1 ] || [[ "${1:-}" != "" && "${1:-}" != --refresh-lock ]]; then
  echo "Usage: bash ./install.sh [--refresh-lock]" >&2; exit 2
fi
command -v uv >/dev/null || { echo "uv is required." >&2; exit 1; }
lock_runtime
require_stopped
test ! -L "${SERVICE_ROOT}/.venv" || { echo "Refusing linked .venv." >&2; exit 1; }
if [ -e "${SERVICE_ROOT}/.venv" ]; then
  if [ ! -x "${VENV_PYTHON}" ] || ! "${VENV_PYTHON}" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 13))'; then
    echo "Incompatible .venv; back it up and rebuild on this host with Python 3.13." >&2; exit 1
  fi
fi
cd "${SERVICE_ROOT}"
if [ "${1:-}" = --refresh-lock ]; then
  uv lock --config-file "${UV_CONFIG}" --no-python-downloads
fi
test -f uv.lock || { echo "Missing uv.lock; use install.sh --refresh-lock after dependency changes." >&2; exit 1; }
uv lock --check --offline
REQUIREMENTS_FILE="${RUNTIME_DIR}/requirements.lock.txt"
uv export --config-file "${UV_CONFIG}" --offline --frozen --all-groups --no-emit-project \
  --no-header --no-annotate --format requirements.txt --output-file "${REQUIREMENTS_FILE}" --quiet
if grep -Eq '://| @ |^-e |^[./~]|^--' "${REQUIREMENTS_FILE}"; then
  echo "Only registry dependencies support this index-based installation." >&2; exit 1
fi
if [ ! -d .venv ]; then
  uv venv --config-file "${UV_CONFIG}" --no-python-downloads .venv
fi
require_python
SYNC_ARGS=(--require-hashes "${REQUIREMENTS_FILE}")
if [ -d "${SERVICE_ROOT}/wheels" ]; then
  SYNC_ARGS=(--no-index --find-links "${SERVICE_ROOT}/wheels" "${SYNC_ARGS[@]}")
fi
uv pip sync --config-file "${UV_CONFIG}" --python "${VENV_PYTHON}" --no-python-downloads \
  "${SYNC_ARGS[@]}"
echo "Agent service dependencies installed."
