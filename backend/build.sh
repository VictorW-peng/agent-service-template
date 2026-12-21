#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/scripts/common.sh"
ENVIRONMENT="${1:-production}"
if [ "$#" -gt 1 ] || [[ "${ENVIRONMENT}" != local && "${ENVIRONMENT}" != test && "${ENVIRONMENT}" != production ]]; then
  echo "Usage: bash ./build.sh [local|test|production]" >&2; exit 2
fi
lock_runtime
require_stopped
cd "${SERVICE_ROOT}"
require_python
"${VENV_PYTHON}" scripts/build_artifact.py "${ENVIRONMENT}"
