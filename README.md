# 🎵 Discord Music Bot

<!-- Developer: Gamer Aditya -->

A clean, fast, single-file Discord Music Bot for **Windows**, **Linux VPS**, **Docker**, and **Pterodactyl/Pelican** panels (Python 3.10 – 3.14).

---

## ⚙️ Configuration (`.env`)

Only 4 clean variables are needed:

```env
DISCORD_TOKEN="your_discord_bot_token_here"
FOOTER_TEXT=""
SPOTIFY_CLIENT_ID=""
SPOTIFY_CLIENT_SECRET=""
```

Or run `python3 bot.py --setup` for an interactive prompt. Optional `cookies.txt` placed next to `bot.py` is auto-detected.

---

## 🚀 Easy Installation & Update

### Ubuntu / Debian VPS (Quick Install)
```bash
apt update -y
apt install python3 python3-pip ffmpeg libopus0 git -y
pip install -r requirements.txt --break-system-packages --ignore-installed
python3 bot.py
```

Or use the all-in-one installer / updater manager:
```bash
sudo bash install.sh
```
- `[1] Install Music Bot` — installs Python + `python3-pip`, installs dependencies with `--break-system-packages --ignore-installed`, configures `.env`, and enables auto-start.
- `[4] Update Music Bot` — pulls the latest update from GitHub while preserving `.env`, updates Python requirements, and restarts cleanly.

### Pterodactyl / Pelican Panel
Set startup command to `python3 bot.py` (or `./start.sh`) and configure `DISCORD_TOKEN` in `.env` or panel variables.

---

## 🎮 Slash Commands

`/play` `/search` `/radio` `/autoplay` `/pause` `/resume` `/skip` `/previous` `/replay` `/stop` `/seek` `/jump` `/queue` `/nowplaying` `/panel` `/volume` `/loop` `/shuffle` `/move` `/remove` `/clear` `/filter` `/history` `/favorite` `/lyrics` `/247` `/join` `/disconnect` `/ping` `/help`
