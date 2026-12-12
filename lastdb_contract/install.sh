#!/usr/bin/env bash
# Throwaway venv: Homebrew Python on macos-15 is PEP 668 externally-managed.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
VENV="${RUNNER_TEMP:?}/lastdb-contract-venv"
python3 -m venv "$VENV"
"$VENV/bin/python" -m pip install -r "$ROOT/requirements.txt"
echo "$VENV/bin" >> "${GITHUB_PATH:?}"
