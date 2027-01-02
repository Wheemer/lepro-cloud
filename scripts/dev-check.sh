#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
test -x .venv/bin/python || { echo 'Run scripts/dev-vm-setup.sh first'; exit 1; }
.venv/bin/ruff check .
.venv/bin/python -m pytest
.venv/bin/python -m compileall custom_components/lepro_cloud/*.py tests