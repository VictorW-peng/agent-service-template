#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/scripts/common.sh"
[ "$#" -eq 0 ] || { echo "Usage: bash ./verify.sh" >&2; exit 2; }
lock_runtime
require_stopped
cd "${SERVICE_ROOT}"
uv lock --check --offline
require_python
"${VENV_PYTHON}" -m pytest -q
