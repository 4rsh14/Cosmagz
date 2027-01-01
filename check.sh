#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if ! command -v uv >/dev/null 2>&1; then
    echo "[cosmagz] uv not found in PATH. Run ./setup.sh first."
    exit 1
fi

if [ ! -d ".venv" ]; then
    echo "[cosmagz] .venv not found. Run ./setup.sh first."
    exit 1
fi

echo "[cosmagz] Running setup check..."
uv run python -X utf8 scripts/check_setup.py
