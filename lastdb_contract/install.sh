#!/usr/bin/env bash
set -euo pipefail
python3 -m pip install --user -r "$(cd "$(dirname "$0")" && pwd)/requirements.txt"
echo "$HOME/.local/bin" >> "${GITHUB_PATH:?}"
