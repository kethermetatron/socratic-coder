#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export SOCRATIC_HOME="$ROOT_DIR"
export STREAMLIT_BROWSER_GATHER_USAGE_STATS=false

if [ ! -x "$ROOT_DIR/.venv/bin/python" ]; then
  echo "[Setup] Creating isolated .venv and installing dependencies..."
  python3 -m venv "$ROOT_DIR/.venv"
  "$ROOT_DIR/.venv/bin/python" -m pip install -e "$ROOT_DIR"
fi

exec "$ROOT_DIR/.venv/bin/python" -m socratic_coder.launcher "$@"
