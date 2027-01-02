#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PYTHON="${PYTHON:-python3}"
UV="$(command -v uv)"
echo "==> lepro-cloud dev setup in $ROOT"
"$UV" venv .venv --python "$PYTHON" 2>/dev/null || true
"$UV" pip install --python .venv/bin/python --require-hashes -r requirements-test.txt
.venv/bin/python -m compileall -q custom_components/lepro_cloud/*.py tests
echo "==> venv: .venv/bin/python $(.venv/bin/python --version)"
echo "==> run CI locally: ./scripts/dev-check.sh"
if [[ "${BUILD_HA_IMAGES:-0}" == "1" ]]; then
  for ver in 2026.4.0 2026.10.4; do
    echo "==> docker build lepro-test:$ver"
    docker build -f tests/Dockerfile.ha --build-arg "HA_VERSION=$ver" -t "lepro-test:$ver" .
  done
fi