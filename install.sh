#!/usr/bin/env bash
# ==============================================================================
# Linux KVM VPS / Ubuntu / Debian Installation Script for Discord Music Bot
# ==============================================================================

set -e

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

echo -e "${BLUE}===================================================================${NC}"
echo -e "${BLUE}     DISCORD MUSIC BOT - LINUX VPS ENVIRONMENT SETUP               ${NC}"
echo -e "${BLUE}===================================================================${NC}"

if [ "$EUID" -ne 0 ]; then
    SUDO="sudo"
else
    SUDO=""
fi

echo -e "\n${YELLOW}[1/6] Installing system packages (Python 3, FFmpeg, libopus)...${NC}"
if command -v apt-get &> /dev/null; then
    $SUDO apt-get update -y
    $SUDO apt-get install -y python3 python3-pip python3-venv ffmpeg libopus0 libopus-dev libffi-dev build-essential curl git
elif command -v dnf &> /dev/null; then
    $SUDO dnf install -y epel-release || true
    $SUDO dnf install -y python3 python3-pip ffmpeg opus opus-devel libffi-devel gcc curl git
elif command -v pacman &> /dev/null; then
    $SUDO pacman -Sy --noconfirm python python-pip ffmpeg opus
else
    echo -e "${YELLOW}Warning: Unknown package manager. Ensure Python 3.10+, pip, FFmpeg, and libopus0 are installed.${NC}"
fi

echo -e "\n${YELLOW}[2/6] Verifying Python 3 version...${NC}"
if ! command -v python3 &> /dev/null; then
    echo -e "${RED}Error: Python 3 was not found!${NC}"
    exit 1
fi
PY_VER=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
echo -e "Python Version Detected: ${GREEN}$PY_VER${NC}"

echo -e "\n${YELLOW}[3/6] Setting up isolated virtual environment (.venv)...${NC}"
if [ ! -d ".venv" ]; then
    python3 -m venv .venv
    echo -e "${GREEN}Created .venv${NC}"
else
    echo "Virtual environment .venv already exists."
fi

echo -e "\n${YELLOW}[4/6] Installing Python dependencies inside .venv...${NC}"
.venv/bin/python3 -m pip install --upgrade pip setuptools wheel
.venv/bin/python3 -m pip install -r requirements.txt

echo -e "\n${YELLOW}[5/6] Verifying system FFmpeg...${NC}"
if [ -x "/usr/bin/ffmpeg" ]; then
    echo -e "${GREEN}System FFmpeg detected at /usr/bin/ffmpeg${NC}"
elif command -v ffmpeg &> /dev/null; then
    echo -e "${GREEN}System FFmpeg detected at $(which ffmpeg)${NC}"
else
    echo -e "${RED}FFmpeg not found! Install ffmpeg or set FFMPEG_PATH in .env.${NC}"
fi

echo -e "\n${YELLOW}[6/6] Checking .env configuration...${NC}"
if [ ! -f ".env" ] && [ -f ".env.example" ]; then
    cp .env.example .env
    echo -e "${GREEN}Created .env from .env.example. Edit .env and add your DISCORD_TOKEN.${NC}"
fi

echo -e "\n${BLUE}===================================================================${NC}"
echo -e "${GREEN}   SETUP COMPLETE! Running local healthcheck...                    ${NC}"
echo -e "${BLUE}===================================================================${NC}"
.venv/bin/python3 healthcheck.py || true

echo -e "\nTo start the bot:"
echo -e "  ${GREEN}./start.sh${NC}\n"
