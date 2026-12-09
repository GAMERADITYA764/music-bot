# 🎵 High-Fidelity Discord Music Bot

A reliable, single-file Discord Music Bot engineered for **Linux KVM VPS**, **Ubuntu/Debian**, **Pterodactyl/WispByte containers**, and **Python 3.10 – 3.14** hosts.

---

## ✨ Key Features & Fixes

- **System FFmpeg & Opus Audio Engine**:
  - Uses system FFmpeg (`/usr/bin/ffmpeg`, `PATH`, or `FFMPEG_PATH`) — zero `imageio-ffmpeg` or static binary downloads.
  - Explicit `libopus` loader (`libopus.so.0`, multiarch paths) for minimal containers.
  - Passes `yt-dlp` HTTP headers (`User-Agent`) and protocol-aware `-reconnect` flags to FFmpeg, with per-track stderr diagnostics and source cleanup.
  - Enforces IPv4 (`YTDLP_FORCE_IPV4=true`) by default to eliminate Googlevideo IPv6 timeouts on VPS/containers.
- **Legitimate Spotify Integration**:
  - Caches Spotify OAuth bearer tokens with automatic expiry refresh and retry on `401`.
  - Handles invalid credentials cleanly without crashing or exposing secrets.
  - Supports Spotify tracks, albums, paginated playlists, `intl-xx` URLs, `spotify:` URIs, and `spotify.link` shortlinks, with public Embed/oEmbed fallback.
  - Resolves Spotify metadata into playable audio tracks via supported providers (never streams Spotify preview/DRM URLs directly).
- **Resilient YouTube & SoundCloud Playback**:
  - Lazy stream URL resolution right before playback prevents expired CDN link failures.
  - Clear, human-readable error reporting for age-restricted, bot-verified, private, geo-blocked, or unavailable videos (no infinite retry loops).
  - Supports authorized `YTDLP_COOKIES_PATH` when provided.
- **Per-Guild Isolation & Premium UI**:
  - Separate `GuildPlayer` state, queue, volume, loop mode (`off`, `track`, `queue`), equalizer filter, autoplay, and 24/7 mode per server.
  - Interactive Now Playing panel with working persistent buttons (`⏯️ Pause/Resume`, `⏮️ Previous`, `⏭️ Skip`, `⏹️ Stop`, `🔍 Search`, `🔁 Loop`, `🔀 Shuffle`, `🔉/🔊 Volume`, `📜 Queue`, and `🎛️ Equalizer`), plus paginated `/queue` and `/remove` autocomplete.

---

## 🎮 Slash Commands

| Command | Description |
| :--- | :--- |
| `/play` | 🎵 Play your favourite song or search for music |
| `/pause` | ⏸️ Pause the currently playing song |
| `/resume` | ▶️ Resume your favourite music |
| `/skip` | ⏭️ Skip the current track |
| `/stop` | ⏹️ Stop playback and clear the queue |
| `/queue` | 📜 View all upcoming songs in the queue |
| `/nowplaying` | 🎧 See what's currently playing |
| `/volume` | 🔊 Adjust the music volume |
| `/loop` | 🔁 Enable or disable song and queue looping |
| `/shuffle` | 🔀 Shuffle your music queue |
| `/remove` | 🗑️ Remove a song from the queue (with autocomplete) |
| `/clear` | 🧹 Clear all upcoming songs |
| `/seek` | ⏩ Jump to a specific position in the song |
| `/previous` | ⏮️ Play the previous song |
| `/lyrics` | 📝 Find lyrics for the currently playing song |
| `/247` | 🌙 Enable or disable 24/7 voice-channel mode |
| `/disconnect` | 👋 Disconnect the music bot from voice chat |
| `/join` | 🔊 Connect the music bot to your current voice channel |
| `/move` | ↕️ Move a queued track to a new position |
| `/filter` | 🎛️ Apply FFmpeg audio equalizer filters |
| `/panel` | 🎛️ Post or refresh the interactive Music Control Panel |
| `/autoplay` | ♾️ Toggle smart autoplay recommendations when queue finishes |
| `/ping` | 🏓 Check Gateway WebSocket latency and host uptime |
| `/status` | 📊 Inspect FFmpeg, Opus, Spotify, and active audio streams |
| `/musicdiagnostics` | 🩺 Owner/Admin-only universal network, UDP/STUN, voice & dependency diagnostics |

---

## 🚀 All-In-One Installation & Management (Ubuntu 22.04/24.04 & Debian 12/13)

Install, configure, update, restart, monitor logs, and uninstall everything from a single script (`install.sh`):

```bash <(curl -fsSL https://raw.githubusercontent.com/GAMERADITYA764/music-bot/main/install.sh)```

Select `[1] Install Music Bot` from the **MUSIC BOT MANAGER** menu. The installer automatically:
- Detects your Linux distribution, package manager, disk space, network connectivity, and init system (`systemd` or non-systemd container fallback).
- Installs required dependencies (`python3`, `python3-pip`, `python3-venv`, `git`, `ffmpeg`, `libopus0`, and build tools if needed).
- Sets up `/opt/music-bot` with an isolated `.venv` virtual environment.
- Prompts interactively for `DISCORD_TOKEN` (hidden input), `COMMAND_PREFIX` (default `/`), `FOOTER_TEXT` (default `Made by Gamer Aditya`), and optional Spotify credentials, saved securely to `.env` (`chmod 600`).
- Configures automatic startup on reboot and crash recovery, starts the bot, and verifies it is running.

### Management Menu Options
| Option | Action |
| :--- | :--- |
| `[1]` | Install Music Bot (or update/reconfigure existing installation) |
| `[2]` | Restart Music Bot safely without duplicate processes |
| `[3]` | Uninstall Music Bot (with option to preserve `.env`, database, and backups) |
| `[4]` | Update Music Bot from GitHub safely with automatic backups and stash preservation |
| `[5]` | Check live Bot Status (PID, uptime, service state, Python, FFmpeg, Spotify) |
| `[6]` | View Bot Logs (recent, live follow, error, startup, and manager action logs) |
| `[7]` | Edit Bot Configuration individually without overwriting other `.env` values |

### Environment Variables (`.env`)
```env
DISCORD_TOKEN=your_discord_bot_token_here
COMMAND_PREFIX=/
FOOTER_TEXT=Made by Gamer Aditya
SPOTIFY_CLIENT_ID=
SPOTIFY_CLIENT_SECRET=
MUSIC_DEFAULT_VOLUME=50
MUSIC_247_ENABLED=false
YTDLP_FORCE_IPV4=true
MAX_QUEUE_SIZE=250
LOG_LEVEL=INFO
```

### Pterodactyl / WispByte Python Egg
1. Ensure the container image includes `ffmpeg` and `libopus0` (or install via container startup/packages).
2. Set startup command to install `requirements.txt` and run `python3 bot.py`.
3. Configure `.env` or container environment variables (`DISCORD_TOKEN`, `COMMAND_PREFIX`, `FOOTER_TEXT`, `MUSIC_DEFAULT_VOLUME`, `MUSIC_247_ENABLED`, etc.).

### Documentation & Guides
- **[INSTALL.md](INSTALL.md)** — Setup guide for Ubuntu 20.04–24.04+, Debian 11–13+, KVM/QEMU, Proxmox LXC, OpenVZ, Docker/Podman/Kubernetes, Pterodactyl/Pelican, and Dedicated servers.
- **[NETWORK_DIAGNOSTICS.md](NETWORK_DIAGNOSTICS.md)** — How `/musicdiagnostics` and `network_diagnostics.py` verify DNS, TCP 443, IPv4/IPv6, and bidirectional UDP/STUN without hardcoding Discord endpoints.
- **[TROUBLESHOOTING.md](TROUBLESHOOTING.md)** — Symptom-by-symptom fixes for voice timeouts, UDP blocks, `4017` DAVE E2EE, `4006`/`4014`/`4015`/`4021` close codes, FFmpeg/Opus errors, and container limitations.
