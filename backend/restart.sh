#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/scripts/common.sh"
prepare_start "$@"
uv lock --check --offline --no-python-downloads
stop_service
start_service
