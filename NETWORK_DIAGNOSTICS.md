# Network Diagnostics & Voice Telemetry Guide

## Overview

Discord voice connections use **two separate protocols**:
1. **TCP / WSS (port 443)** — Discord Gateway (`gateway.discord.gg`) and Voice WebSocket (`wss://<dynamic-endpoint>/?v=8`).
2. **UDP (dynamic endpoint IP + dynamic port)** — Discord IP Discovery (74-byte UDP request/reply) and encrypted Opus voice media (with DAVE E2EE via `davey` + `PyNaCl`).

Because UDP is connectionless, calling `socket.sendto()` succeeds even when a firewall, NAT table, container bridge, or hosting provider silently drops all return UDP packets. That causes `discord.py` voice connections to hang during UDP IP discovery and eventually raise a generic `TimeoutError`.

The bot solves this with two modular components:
- `network_diagnostics.py` — Universal read-only environment, network, firewall, dependency, and bidirectional UDP probe engine.
- `voice_manager.py` — `DiagnosticVoiceClient` + `VoiceConnectionManager` using supported `discord.py` APIs to record exact handshake stages, close codes, and perform bounded queue-preserving recovery.

---

## How Probes Work (Zero Hardcoded Discord Voice IPs)

1. **System & Virtualization Detection**:
   - Reads `/etc/os-release`, DMI strings (`/sys/class/dmi/id/*`), cgroups (`/proc/1/cgroup`), container markers (`/.dockerenv`, `/run/.containerenv`, `/proc/vz`), and panel env markers (`P_SERVER_UUID`, `PTERODACTYL_SERVER_ID`).
   - Classifies KVM, QEMU, Proxmox KVM, Proxmox LXC, OpenVZ, VMware, Hyper-V, Bare-Metal, Docker, Podman, Kubernetes, and Pterodactyl/Pelican.
2. **Interface, Gateway & Read-Only Firewall Inspection**:
   - Reads `/proc/net/route`, `ip addr`, `ip -6 route`, and `/etc/resolv.conf`.
   - Masks private IP octets when displaying `/musicdiagnostics` inside Discord.
   - Reads `ufw`, `firewall-cmd`, `nft`, `iptables` only if privileges allow; never modifies rules or disables firewalls.
3. **DNS & TCP Gateway Probes**:
   - Resolves `gateway.discord.gg` and measures resolution latency.
   - Tests TCP port 443 handshakes separately over **IPv4** and **IPv6** to detect broken IPv6 routes.
4. **Bidirectional UDP Verification (Never Trusts `sendto()` Alone)**:
   - **UDP Socket Creation**: Verifies OS/container allows `AF_INET, SOCK_DGRAM` creation and binding.
   - **UDP Port 53 Roundtrip**: Sends a real RFC 1035 DNS query over UDP and verifies a matching transaction ID reply is received via `recvfrom()`.
   - **High-Port UDP (STUN) Roundtrip**: Sends an RFC 5389 STUN Binding Request to `stun.l.google.com:19302` / `stun.cloudflare.com:3478` and verifies a matching 12-byte STUN transaction ID reply is received via `recvfrom()`.
   - If TCP 443 succeeds and UDP `sendto()` succeeds, **but** UDP `recvfrom()` times out, `network_diagnostics.py` flags **`Upstream UDP Restriction: LIKELY BLOCKED`**.

---

## Running Diagnostics

### In Discord (Owner / Server Admin Only)
```text
/musicdiagnostics deep_check:True attach_report:False
```
- Ephemeral response (visible only to the invoking owner/admin).
- Displays `PASS` / `WARNING` / `FAIL` across **System**, **Network**, **Discord**, **Music**, and **Troubleshooting**.
- Set `attach_report:True` to download a sanitized `music_diagnostics_report.txt`.

### From CLI / Container Console
```bash
# Safe masked report
.venv/bin/python3 network_diagnostics.py

# Quick check without live TCP/UDP probes
.venv/bin/python3 network_diagnostics.py --quick

# Unmasked local IP/gateway output for host debugging
.venv/bin/python3 network_diagnostics.py --unmask
```
