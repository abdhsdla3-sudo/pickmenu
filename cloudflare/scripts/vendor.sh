#!/usr/bin/env bash
# Pyodide용 패키지(cryptography 등)를 python_modules/에 받는다. Linux·macOS·WSL·CI에서 실행한다.
# (2026-12 기준 pywrangler의 패키지 설치는 Windows에서 동작하지 않는다.)
set -euo pipefail
cd "$(dirname "$0")/.."
if ! command -v uv >/dev/null 2>&1; then
  python3 -m venv .venv-tools
  .venv-tools/bin/pip install -q uv
  export PATH="$PWD/.venv-tools/bin:$PATH"
fi
uvx --from workers-py pywrangler sync
du -sh python_modules
