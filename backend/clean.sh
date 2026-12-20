#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/scripts/common.sh"
[ "$#" -eq 0 ] || { echo "Usage: bash ./clean.sh" >&2; exit 2; }
lock_runtime
require_stopped
# Clean only disposable source artifacts; retain logs, config, venvs and PID diagnostics.
for name in dist .pytest_cache .ruff_cache .mypy_cache; do
  target="${SERVICE_ROOT}/${name}"
  [ ! -L "${target}" ] || { echo "Refusing symlink: ${target}" >&2; exit 1; }
  if [ -d "${target}" ]; then
    [ "$(cd "${target}" && pwd -P)" = "${target}" ] || exit 1
    rm -rf -- "${target}"
  fi
done
echo "Agent build and verification caches cleaned; runtime/configuration retained."
