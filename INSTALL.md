# Installation Guide — Universal Hosting Environments

This guide covers installing and running the Discord Music Bot across Linux VPS, containers, hosting panels, and dedicated servers without requiring Docker or assuming systemd/root where unavailable.

---

## 1. Quick All-In-One Linux VPS Installation (Ubuntu / Debian)

Supported OSes:
- **Ubuntu** 20.04, 22.04, 24.04 and newer
- **Debian** 11, 12, 13 and newer
- **Virtualization**: KVM, QEMU, Proxmox KVM, VMware, Hyper-V, Bare-Metal / Dedicated

```bash
git clone https://github.com/GAMERADITYA764/music-bot.git
cd music-bot
chmod +x install.sh
sudo ./install.sh
```

Select **`[1] Install Music Bot`** from the menu. The installer detects your OS, installs required system dependencies (`python3`, `python3-pip`, `python3-venv`, `git`, `ffmpeg`, `libopus0`, and build tools if required), creates `/opt/music-bot/.venv`, prompts securely for `.env`, configures `systemd` (or non-systemd fallback), and starts the bot.

---

## 2. Manual Virtual Environment Installation (Non-Root / Existing `.venv`)

If you do not have `sudo`/root access or already have Python 3.10–3.14 installed:

### System Packages (ask host admin if non-root)
- **Ubuntu / Debian**:
  ```bash
  sudo apt-get update
  sudo apt-get install -y python3 python3-pip python3-venv ffmpeg libopus0 git
  ```
- **RHEL / AlmaLinux / Rocky / Fedora**:
  ```bash
  sudo dnf install -y python3 python3-pip ffmpeg opus git
  ```
- **Arch Linux**:
  ```bash
  sudo pacman -Sy --noconfirm python python-pip ffmpeg opus git
  ```

### Python Environment
```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install --upgrade pip setuptools wheel
python3 -m pip install -r requirements.txt
```

Configure `.env` from `.env.example`, verify dependencies, and start:
```bash
cp .env.example .env
chmod 600 .env
# Edit .env and set DISCORD_TOKEN
python3 network_diagnostics.py
python3 -u bot.py
```

---

## 3. Environment-Specific Notes

### KVM / QEMU / Proxmox KVM / VMware / Hyper-V / Dedicated Servers
- Full kernel network stack; both `systemd` and stateful firewall inspection (`ufw`, `nftables`, `iptables`, `firewalld`) are supported.
- Ensure outbound **TCP 443** (Discord Gateway & Voice WebSocket) and **outbound UDP + stateful `ESTABLISHED,RELATED` return UDP** are permitted by your host firewall and provider edge firewall.

### Proxmox LXC / LXC Containers / OpenVZ
- Containers share the host kernel and may lack `systemd` or firewall inspection privileges.
- `install.sh` automatically detects non-systemd containers and configures a `flock`-guarded background watchdog + `@reboot` cron entry.
- **Voice UDP requirement**: If `network_diagnostics.py` shows `High-Port UDP (STUN) Roundtrip: FAIL`, outbound UDP replies are filtered by the host bridge/firewall or OpenVZ/Proxmox host node. That requires **host/hypervisor administrator intervention** (never attempt to modify the host from inside an unprivileged container).

### Docker / Docker Compose / Podman / Kubernetes
- **Ensure system packages in image**: `python3`, `ffmpeg`, `libopus0`, plus `requirements.txt` (`discord.py[voice]`, `PyNaCl`, `davey`, `yt-dlp`, `aiohttp`, `python-dotenv`).
- **Networking**:
  - Bridge mode requires outbound UDP + host conntrack (`ESTABLISHED,RELATED`).
  - If symmetric/strict NAT drops high-port Discord UDP discovery packets, test host networking (`--network=host` in Docker/Podman) where security policy permits.
- **Read-only rootfs**: If `/logs` is not writable, `bot.py` automatically falls back to `stdout` logging without crashing.

### Pterodactyl / Pelican Panel (Python Egg)
1. Ensure the egg/Docker image includes `ffmpeg` and `libopus0`.
2. Set `requirements.txt` installation in the egg startup or install into `.venv`.
3. Set `DISCORD_TOKEN` (and optional `COMMAND_PREFIX`, `FOOTER_TEXT`, `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `YTDLP_FORCE_IPV4=true`) in `.env` or panel Startup Variables.
4. Startup file: `bot.py`.
5. Run `python3 network_diagnostics.py` in the panel console or `/musicdiagnostics` in Discord to confirm bidirectional UDP is permitted by the panel node's Docker bridge & host firewall.
