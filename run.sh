#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if ! command -v uv >/dev/null 2>&1; then
    echo "[cosmagz] uv not found in PATH. Running setup..."
    COSMAGZ_AUTO_SETUP=1 bash setup.sh
fi

if [ ! -d ".venv" ]; then
    echo "[cosmagz] Virtual environment not found. Running setup..."
    COSMAGZ_AUTO_SETUP=1 bash setup.sh
fi

if [ ! -f ".env" ]; then
    if [ -f ".env.example" ]; then
        cp ".env.example" ".env"
        echo "[cosmagz] Created .env from .env.example."
        echo "[cosmagz] Please edit .env with your TELEGRAM_BOT_TOKEN before running."
        exit 1
    else
        echo "[cosmagz] ERROR: .env file not found."
        exit 1
    fi
fi

mkdir -p data logs

echo "[cosmagz] Running preflight check..."
uv run python -X utf8 scripts/check_setup.py

echo "[cosmagz] Starting bot..."
uv run python -X utf8 -m app.main
