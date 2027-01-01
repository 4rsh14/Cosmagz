#!/usr/bin/env bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "[cosmagz] Setting up environment with uv..."

if ! command -v uv >/dev/null 2>&1; then
    echo "[cosmagz] uv not found in PATH."
    echo "[cosmagz] Attempting to install uv..."
    if command -v curl >/dev/null 2>&1; then
        curl -LsSf https://astral.sh/uv/install.sh | sh
    elif command -v wget >/dev/null 2>&1; then
        wget -qO- https://astral.sh/uv/install.sh | sh
    else
        echo "[cosmagz] ERROR: Neither curl nor wget found. Please install uv manually: https://github.com/astral-sh/uv"
        exit 1
    fi
    export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
    if ! command -v uv >/dev/null 2>&1; then
        echo "[cosmagz] ERROR: uv installation failed or not found in PATH."
        echo "[cosmagz] Please install uv manually: https://github.com/astral-sh/uv"
        exit 1
    fi
fi

echo "[cosmagz] Syncing dependencies with uv..."
uv sync --extra dev

mkdir -p data logs

if [ ! -f ".env" ]; then
    if [ -f ".env.example" ]; then
        cp ".env.example" ".env"
        echo "[cosmagz] Created .env from .env.example"
    fi
fi

echo ""
echo "[cosmagz] Setup complete."
if [ "${COSMAGZ_AUTO_SETUP}" = "1" ]; then
    exit 0
fi

echo "[cosmagz] Next: edit .env (set TELEGRAM_BOT_TOKEN, ADMIN_TELEGRAM_ID), then run: ./run.sh"
