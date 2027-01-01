#!/usr/bin/env bash
# Stop cosmagz bot running processes

echo "[cosmagz] Stopping running cosmagz processes..."
pkill -f "python.*app\.main" 2>/dev/null || true
echo "[cosmagz] Stop command completed."
