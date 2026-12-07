#!/usr/bin/env bash
# ==============================================================================
# Production Startup Script for Linux VPS & Python Containers
# ==============================================================================

set -e

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd "$DIR"

if [ -f ".venv/bin/python3" ]; then
    PYTHON_EXEC=".venv/bin/python3"
elif [ -f "venv/bin/python3" ]; then
    PYTHON_EXEC="venv/bin/python3"
elif command -v python3 &> /dev/null; then
    PYTHON_EXEC="python3"
else
    echo "Error: Python 3 executable not found! Run ./install.sh first."
    exit 1
fi

if [ ! -f ".env" ] && [ -z "${DISCORD_TOKEN:-}" ]; then
    echo "Error: .env file not found and DISCORD_TOKEN is not set!"
    echo "Copy .env.example to .env and configure your DISCORD_TOKEN."
    exit 1
fi

echo "Running pre-flight diagnostics..."
$PYTHON_EXEC healthcheck.py

echo "Starting Discord Music Bot..."
exec $PYTHON_EXEC bot.py
