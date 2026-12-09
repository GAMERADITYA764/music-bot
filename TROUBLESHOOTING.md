# Voice Connection & Audio Troubleshooting Guide

Use `/musicdiagnostics` in Discord or run `python3 network_diagnostics.py` on your host/container to identify the failing layer before applying a fix.

---

## 1. Voice Connection Timeout (`udp_ip_discovery` / `got_voice_server_update`)

**Symptom**: Bot fails to join voice with a timeout at stage `udp_ip_discovery`, and `/musicdiagnostics` shows:
- `TCP 443`: `PASS`
- `UDP Socket`: `PASS`
- `UDP STUN`: `FAIL (UDP send succeeded, but recvfrom() timed out)`

**Root Cause**: Outbound UDP packets leave the host/container, but return UDP packets from remote voice servers are dropped by NAT, conntrack, host firewall, or provider DDoS filtering.

**Solutions by Environment**:
- **KVM / Dedicated Server (Root/Sudo)**:
  - Ensure stateful tracking allows return traffic:
    - UFW: `sudo ufw default allow outgoing` (and verify `ufw status verbose`).
    - iptables/nftables: confirm `ct state established,related accept` is present on `INPUT`.
  - Check your cloud/VPS provider's external security group / network firewall (outside the VM) allows outbound UDP and return traffic.
- **Docker / Podman**:
  - Verify host `conntrack` and Docker NAT rules permit bidirectional UDP.
  - If symmetric/strict bridge NAT drops ephemeral UDP replies, test running the container with `--network=host` (only if appropriate for your host security model).
- **Proxmox LXC / OpenVZ / Pterodactyl / Pelican**:
  - Unprivileged containers cannot alter host firewall or conntrack rules.
  - Contact your **hosting provider or Proxmox/panel administrator** and ask them to verify outbound high-port UDP + `ESTABLISHED,RELATED` return UDP packets are allowed for your container/bridge (`pterodactyl0` / `vmbr0`).

---

## 2. Close Code `4017` — DAVE E2EE Required

**Symptom**: Voice connection rejected with `Close Code 4017` or `davey library needed`.

**Root Cause**: Discord enforces DAVE end-to-end encrypted voice on supported channels; older `discord.py` (< 2.5/2.7) or missing `davey` fails the handshake.

**Solution**:
```bash
.venv/bin/python3 -m pip install --upgrade "discord.py[voice]>=2.5.0,<3.0.0" "davey>=0.1.0" "PyNaCl>=1.5.0,<1.6.0"
```

---

## 3. Close Code `4006` / `4014` / `4015` / `4021`

- **`4006` (Session Invalidated)**: Usually caused by rapid join/leave or stale `VoiceClient`. `VoiceConnectionManager` cleans up stale sessions (`disconnect(force=True)` + settle delay) and retries with exponential backoff automatically.
- **`4015` (Voice Server Crashed)** / Transient Drop: `on_voice_state_update` + `VoiceConnectionManager.schedule_recovery()` preserves your queue and current track position and automatically reconnects (up to 4 bounded attempts).
- **`4014` (Disconnected by Discord / Moderator)**: If moved or kicked by a moderator (verified via audit log when permitted), recovery stops cleanly rather than fighting moderators.
- **`4021` (Rate Limited)**: Wait 30–60 seconds before retrying `/play` or `/join`.

---

## 4. `libopus` or `PyNaCl` Missing

**Symptom**: `Opus audio encoder (libopus) could not be loaded` or `PyNaCl library needed`.

**Solutions**:
- Ubuntu / Debian: `sudo apt-get install -y libopus0`
- RHEL / Alma / Rocky: `sudo dnf install -y opus`
- Python packages: `.venv/bin/python3 -m pip install -r requirements.txt`

---

## 5. Broken IPv6 / Slow YouTube or Discord Connections

**Symptom**: `IPv6 HTTPS` shows `WARNING` in `/musicdiagnostics` while `IPv4 HTTPS` is `PASS`.

**Solution**: Keep `YTDLP_FORCE_IPV4=true` in `.env`. Discord voice UDP already uses IPv4, and forcing IPv4 in `yt-dlp` avoids IPv6 timeout stalls on VPS hosts with unrouted IPv6 interfaces.

---

## 6. FFmpeg Not Found or Audio Cuts Early

- Install system FFmpeg: `sudo apt-get install -y ffmpeg` (or set `FFMPEG_PATH=/path/to/ffmpeg` in `.env`).
- Check `logs/musicbot.log` (automatically rotated at 5 MB x 5 backups) or `sudo ./install.sh` → `[6] View Bot Logs`.
