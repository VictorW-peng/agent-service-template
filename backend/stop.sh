#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/scripts/common.sh"
[ "$#" -eq 0 ] || { echo "Usage: bash ./stop.sh" >&2; exit 2; }
[ "$(uname -s)" = Linux ] || { echo "Lifecycle scripts require Linux (including WSL)." >&2; exit 1; }
lock_runtime
set_process_paths
stop_service
