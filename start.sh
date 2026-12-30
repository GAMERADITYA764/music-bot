#!/usr/bin/env bash
# Developer: Gamer Aditya
set -e

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd "$DIR"

if command -v python3 >/dev/null 2>&1; then
    PYTHON_EXEC="$(command -v python3)"
elif [ -x ".venv/bin/python3" ] && .venv/bin/python3 --version >/dev/null 2>&1; then
    PYTHON_EXEC=".venv/bin/python3"
else
    echo "Error: Python 3 executable not found! Install with: apt install python3 python3-pip -y"
    exit 1
fi

echo "Starting Discord Music Bot ($("$PYTHON_EXEC" --version 2>&1))..."
exec "$PYTHON_EXEC" -u bot.py
