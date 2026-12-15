#!/usr/bin/env bash
# Throwaway venv: Homebrew Python on macos-15 is PEP 668 externally-managed.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
VENV="${RUNNER_TEMP:?}/lastdb-contract-venv"
python3 -m venv "$VENV"
"$VENV/bin/python" -m pip install -r "$ROOT/requirements.txt"
# Same-step callers (setup-command under bash -c) need PATH now; GITHUB_PATH is next-step only.
echo "$VENV/bin" >> "${GITHUB_PATH:?}"
export PATH="$VENV/bin:$PATH"
