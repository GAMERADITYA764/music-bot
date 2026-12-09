"""
==============================================================================
UNIVERSAL NETWORK, ENVIRONMENT & VOICE TROUBLESHOOTING ENGINE
==============================================================================
Read-only, unprivileged-safe diagnostics for Discord Music Bot voice networking
across KVM, QEMU, Proxmox KVM/LXC, OpenVZ, VMware, Hyper-V, Bare-Metal,
Docker, Podman, Kubernetes, Pterodactyl, Pelican, Ubuntu, Debian, and Windows.

Design guarantees:
- Never modifies firewalls, sysctl, hypervisors, or host configurations.
- Never hardcodes Discord voice server IP addresses or ports.
- Never assumes outbound UDP send() proves bidirectional UDP recv() works.
- Never exposes tokens, secrets, or raw environment variables.
==============================================================================
"""

from __future__ import annotations

import asyncio
import ctypes.util
import os
import platform
import random
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple


# ==============================================================================
# DATA MODELS
# ==============================================================================
STATUS_PASS = "PASS"
STATUS_WARN = "WARNING"
STATUS_FAIL = "FAIL"


@dataclass
class CheckResult:
    name: str
    status: str  # PASS | WARNING | FAIL
    summary: str
    details: str = ""
    latency_ms: Optional[float] = None


@dataclass
class EnvironmentInfo:
    os_name: str
    os_version: str
    kernel: str
    architecture: str
    python_version: str
    virtualization: str
    container_runtime: str
    hosting_environment: str
    is_container: bool
    is_root: bool
    can_bind_ipv4: bool
    can_bind_ipv6: bool


@dataclass
class NetworkInfo:
    interfaces: List[str] = field(default_factory=list)
    default_gateway_v4: str = "Unknown"
    default_gateway_v6: str = "Unknown"
    dns_servers: List[str] = field(default_factory=list)
    firewall_status: str = "Unknown / Not Accessible"
    dns_check: Optional[CheckResult] = None
    tcp_gateway_check: Optional[CheckResult] = None
    ipv4_check: Optional[CheckResult] = None
    ipv6_check: Optional[CheckResult] = None
    udp_socket_check: Optional[CheckResult] = None
    udp_dns_roundtrip_check: Optional[CheckResult] = None
    udp_stun_roundtrip_check: Optional[CheckResult] = None
    upstream_udp_restriction: str = "Unknown"


@dataclass
class TroubleshootingAdvice:
    severity: str  # FAIL | WARNING | INFO
    scope: str  # Bot/Config | Root/Host Required | Provider/Hypervisor Required
    issue: str
    cause: str
    solution: str


@dataclass
class DiagnosticReport:
    generated_at: str
    environment: EnvironmentInfo
    network: NetworkInfo
    dependencies: Dict[str, CheckResult] = field(default_factory=dict)
    discord_info: Dict[str, Any] = field(default_factory=dict)
    music_info: Dict[str, Any] = field(default_factory=dict)
    advice: List[TroubleshootingAdvice] = field(default_factory=list)
    overall_status: str = STATUS_PASS


# ==============================================================================
# SAFE SYSTEM HELPERS (NO PRIVILEGE ESCALATION, NO MUTATIONS)
# ==============================================================================
def _read_text_safe(path: str, max_bytes: int = 8192) -> str:
    try:
        p = Path(path)
        if not p.is_file():
            return ""
        with p.open("r", encoding="utf-8", errors="replace") as f:
            return f.read(max_bytes)
    except Exception:
        return ""


def _run_readonly_cmd(cmd: List[str], timeout: float = 3.0) -> Tuple[int, str]:
    exe = shutil.which(cmd[0])
    if not exe:
        return 127, ""
    try:
        proc = subprocess.run(
            [exe, *cmd[1:]],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, (proc.stdout or "").strip()
    except Exception:
        return 1, ""


def _is_root_user() -> bool:
    if os.name == "nt":
        return False
    try:
        return os.geteuid() == 0
    except AttributeError:
        return False


def _mask_private_ip(ip_str: str) -> str:
    """Masks private/local IP details when needed for safe display."""
    if not ip_str:
        return "N/A"
    if ":" in ip_str:
        parts = ip_str.split(":")
        if len(parts) > 3:
            return ":".join(parts[:2]) + ":xxxx::" + parts[-1]
        return ip_str
    octets = ip_str.split(".")
    if len(octets) == 4:
        return f"{octets[0]}.{octets[1]}.x.{octets[3]}"
    return ip_str


# ==============================================================================
# ENVIRONMENT, VIRTUALIZATION & CONTAINER DETECTION
# ==============================================================================
def detect_environment() -> EnvironmentInfo:
    sys_name = platform.system()
    os_name = sys_name
    os_version = platform.release()

    if sys_name == "Linux":
        os_rel = _read_text_safe("/etc/os-release")
        pretty = re.search(r'^PRETTY_NAME=(?:"([^"]+)"|(\S+))', os_rel, re.M)
        ver = re.search(r'^VERSION_ID=(?:"([^"]+)"|(\S+))', os_rel, re.M)
        if pretty:
            os_name = pretty.group(1) or pretty.group(2) or os_name
        if ver:
            os_version = ver.group(1) or ver.group(2) or os_version
    elif sys_name == "Windows":
        os_version = platform.version()

    # Container detection
    container_runtime = "None (Host / VM)"
    is_container = False

    cgroup_txt = _read_text_safe("/proc/1/cgroup") + "\n" + _read_text_safe("/proc/self/cgroup")
    environ_txt = _read_text_safe("/proc/1/environ").replace("\x00", "\n")
    container_env = os.environ.get("container", "").strip().lower()

    if os.path.exists("/.dockerenv") or "docker" in cgroup_txt.lower():
        container_runtime = "Docker"
        is_container = True
    elif os.path.exists("/run/.containerenv") or container_env == "podman" or "libpod" in cgroup_txt.lower():
        container_runtime = "Podman"
        is_container = True
    elif "kubepods" in cgroup_txt.lower() or os.environ.get("KUBERNETES_SERVICE_HOST"):
        container_runtime = "Kubernetes"
        is_container = True
    elif container_env == "lxc" or "lxc" in cgroup_txt.lower() or "container=lxc" in environ_txt.lower():
        container_runtime = "LXC"
        is_container = True
    elif os.path.exists("/proc/vz") and not os.path.exists("/proc/bc"):
        container_runtime = "OpenVZ"
        is_container = True
    elif os.path.exists("/proc/user_beancounters"):
        container_runtime = "OpenVZ"
        is_container = True

    # Panel detection (Pterodactyl / Pelican)
    hosting_env = "Standard Server / VPS"
    if (
        os.environ.get("P_SERVER_UUID")
        or os.environ.get("PTERODACTYL_SERVER_ID")
        or os.environ.get("SERVER_MEMORY")
        and Path("/home/container").exists()
    ):
        if os.environ.get("PELICAN_SERVER_ID") or "pelican" in os.environ.get("P_SERVER_LOCATION", "").lower():
            hosting_env = "Pelican Panel Container"
        else:
            hosting_env = "Pterodactyl Panel Container"
        if not is_container:
            container_runtime = "Docker (Panel Managed)"
            is_container = True

    # Virtualization detection
    virt = "Unknown"
    if sys_name == "Linux":
        rc, virt_out = _run_readonly_cmd(["systemd-detect-virt"], timeout=1.5)
        if rc == 0 and virt_out and virt_out != "none":
            virt = virt_out.upper() if virt_out in ("kvm", "lxc", "qemu", "vmware") else virt_out
        else:
            dmi_product = _read_text_safe("/sys/class/dmi/id/product_name").strip()
            dmi_vendor = _read_text_safe("/sys/class/dmi/id/sys_vendor").strip()
            dmi_bios = _read_text_safe("/sys/class/dmi/id/bios_vendor").strip()
            cpuinfo = _read_text_safe("/proc/cpuinfo")
            combined = f"{dmi_product} {dmi_vendor} {dmi_bios}".lower()
            if container_runtime == "OpenVZ":
                virt = "OpenVZ"
            elif container_runtime == "LXC":
                virt = "Proxmox LXC / LXC"
            elif "proxmox" in combined or ("qemu" in combined and "standard pc" in combined):
                virt = "Proxmox / QEMU-KVM"
            elif "kvm" in combined or "kvm" in cpuinfo.lower():
                virt = "KVM"
            elif "qemu" in combined or "bochs" in combined:
                virt = "QEMU"
            elif "vmware" in combined:
                virt = "VMware"
            elif "microsoft" in combined or "hyper-v" in combined:
                virt = "Hyper-V"
            elif "virtualbox" in combined or "innotek" in combined:
                virt = "VirtualBox"
            elif "xen" in combined:
                virt = "Xen"
            elif is_container:
                virt = f"Container ({container_runtime})"
            elif dmi_product or dmi_vendor:
                virt = f"Bare-Metal ({dmi_vendor or dmi_product})"
            else:
                virt = "Bare-Metal / Restricted DMI"

        if hosting_env == "Standard Server / VPS":
            if "lxc" in virt.lower():
                hosting_env = "LXC / Proxmox LXC Container"
            elif "kvm" in virt.lower() or "qemu" in virt.lower():
                hosting_env = "KVM / QEMU VPS"
            elif is_container:
                hosting_env = f"{container_runtime} Container"
            elif "bare-metal" in virt.lower():
                hosting_env = "Dedicated / Bare-Metal Server"
    elif sys_name == "Windows":
        virt = "Windows Host"
        hosting_env = "Windows Workstation / Server"

    # Quick socket family availability
    can_v4 = False
    can_v6 = False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM):
            can_v4 = True
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM):
            can_v6 = True
    except OSError:
        pass

    return EnvironmentInfo(
        os_name=os_name,
        os_version=str(os_version),
        kernel=platform.release(),
        architecture=platform.machine(),
        python_version=platform.python_version(),
        virtualization=virt,
        container_runtime=container_runtime,
        hosting_environment=hosting_env,
        is_container=is_container,
        is_root=_is_root_user(),
        can_bind_ipv4=can_v4,
        can_bind_ipv6=can_v6,
    )


# ==============================================================================
# INTERFACE, GATEWAY, DNS & FIREWALL INSPECTION (READ-ONLY)
# ==============================================================================
def _inspect_linux_interfaces_and_routes(mask_ips: bool = True) -> Tuple[List[str], str, str]:
    interfaces: List[str] = []
    gw4 = "Unknown"
    gw6 = "Unknown"

    # Parse default IPv4 gateway from /proc/net/route (works without iproute2)
    route_txt = _read_text_safe("/proc/net/route")
    for line in route_txt.splitlines()[1:]:
        cols = line.split()
        if len(cols) >= 8 and cols[1] == "00000000":
            try:
                gw_int = int(cols[2], 16)
                ip_bytes = struct.pack("<I", gw_int)
                raw_gw = socket.inet_ntoa(ip_bytes)
                gw4 = f"{_mask_private_ip(raw_gw) if mask_ips else raw_gw} via {cols[0]}"
                break
            except Exception:
                pass

    rc, ip_addr_out = _run_readonly_cmd(["ip", "-o", "addr", "show"], timeout=2.0)
    if rc == 0 and ip_addr_out:
        seen = {}
        for line in ip_addr_out.splitlines():
            m = re.match(r"^\d+:\s+(\S+)\s+(inet6?)\s+([^/\s]+)", line)
            if not m:
                continue
            iface, fam, addr = m.groups()
            if iface == "lo":
                continue
            disp = _mask_private_ip(addr) if mask_ips else addr
            seen.setdefault(iface, []).append(f"{fam}:{disp}")
        for iface, addrs in seen.items():
            interfaces.append(f"{iface} ({', '.join(addrs[:2])})")

    if not interfaces and os.path.isdir("/sys/class/net"):
        try:
            for iface in sorted(os.listdir("/sys/class/net")):
                if iface == "lo":
                    continue
                state = _read_text_safe(f"/sys/class/net/{iface}/operstate").strip() or "unknown"
                interfaces.append(f"{iface} ({state})")
        except Exception:
            pass

    rc6, ip6_route = _run_readonly_cmd(["ip", "-6", "route", "show", "default"], timeout=2.0)
    if rc6 == 0 and ip6_route:
        first = ip6_route.splitlines()[0]
        m = re.search(r"via\s+(\S+)\s+dev\s+(\S+)", first)
        if m:
            gw6 = f"{_mask_private_ip(m.group(1)) if mask_ips else m.group(1)} via {m.group(2)}"
        else:
            gw6 = "Configured"
    elif "via" not in gw6:
        gw6 = "Not Configured"

    return interfaces, gw4, gw6


def _inspect_dns_servers(mask_ips: bool = True) -> List[str]:
    servers: List[str] = []
    if platform.system() == "Linux":
        resolv = _read_text_safe("/etc/resolv.conf")
        for line in resolv.splitlines():
            line = line.strip()
            if line.startswith("nameserver "):
                ns = line.split()[1]
                # Public DNS servers like 1.1.1.1 / 8.8.8.8 / 9.9.9.9 don't reveal private topology
                if mask_ips and (ns.startswith("10.") or ns.startswith("192.168.") or ns.startswith("172.") or ns.startswith("127.")):
                    servers.append(_mask_private_ip(ns))
                else:
                    servers.append(ns)
    return servers


def _inspect_firewall_readonly(env: EnvironmentInfo) -> str:
    if platform.system() != "Linux":
        return "Windows/Non-Linux Host Firewall"

    if not env.is_root:
        if env.is_container:
            return "Container namespace (host firewall managed outside container)"
        return "Requires root/sudo privileges to inspect UFW/iptables/nftables"

    findings: List[str] = []
    rc, out = _run_readonly_cmd(["ufw", "status"], timeout=2.0)
    if rc == 0 and out:
        first_line = out.splitlines()[0]
        findings.append(f"UFW: {first_line}")

    rc, out = _run_readonly_cmd(["firewall-cmd", "--state"], timeout=2.0)
    if rc == 0 and out:
        findings.append(f"firewalld: {out}")

    rc, out = _run_readonly_cmd(["nft", "list", "ruleset"], timeout=2.0)
    if rc == 0 and out:
        drop_count = len(re.findall(r"\b(drop|reject)\b", out))
        findings.append(f"nftables: active ({drop_count} drop/reject rules)")

    rc, out = _run_readonly_cmd(["iptables", "-S"], timeout=2.0)
    if rc == 0 and out:
        policies = [ln for ln in out.splitlines() if ln.startswith("-P ")]
        findings.append(f"iptables: {'; '.join(policies[:3]) or 'rules present'}")

    return " | ".join(findings) if findings else "No active host firewall tool detected (or empty ruleset)"


# ==============================================================================
# LIVE NETWORK & BIDIRECTIONAL UDP PROBES (NON-BLOCKING ASYNC)
# ==============================================================================
def _build_dns_query(domain: str) -> Tuple[int, bytes]:
    tx_id = random.randint(1000, 65000)
    header = struct.pack("!HHHHHH", tx_id, 0x0100, 1, 0, 0, 0)
    qname = b"".join(bytes([len(part)]) + part.encode("ascii") for part in domain.split(".")) + b"\x00"
    question = qname + struct.pack("!HH", 1, 1)  # Type A, Class IN
    return tx_id, header + question


def _build_stun_binding_request() -> Tuple[bytes, bytes]:
    # RFC 5389 STUN Binding Request: Type=0x0001, Len=0x0000, MagicCookie=0x2112A442, TxID=12 bytes
    tx_id = os.urandom(12)
    packet = struct.pack("!HHI", 0x0001, 0x0000, 0x2112A442) + tx_id
    return tx_id, packet


def _probe_dns_sync(host: str = "gateway.discord.gg") -> CheckResult:
    start = time.monotonic()
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        elapsed = round((time.monotonic() - start) * 1000, 1)
        families = sorted({"IPv6" if i[0] == socket.AF_INET6 else "IPv4" for i in infos})
        return CheckResult(
            name="DNS Resolution",
            status=STATUS_PASS,
            summary=f"Resolved {host} ({'/'.join(families)})",
            latency_ms=elapsed,
        )
    except socket.gaierror as exc:
        elapsed = round((time.monotonic() - start) * 1000, 1)
        return CheckResult(
            name="DNS Resolution",
            status=STATUS_FAIL,
            summary=f"DNS resolution failed for {host}: {exc}",
            latency_ms=elapsed,
        )


def _probe_tcp_sync(host: str, port: int, family: int, label: str, timeout: float = 3.5) -> CheckResult:
    start = time.monotonic()
    try:
        infos = socket.getaddrinfo(host, port, family=family, type=socket.SOCK_STREAM)
        if not infos:
            return CheckResult(name=label, status=STATUS_WARN, summary=f"No {label} address records for {host}")
        af, socktype, proto, _, sa = infos[0]
        with socket.socket(af, socktype, proto) as sock:
            sock.settimeout(timeout)
            sock.connect(sa)
        elapsed = round((time.monotonic() - start) * 1000, 1)
        return CheckResult(
            name=label,
            status=STATUS_PASS,
            summary=f"Connected to {host}:{port}",
            latency_ms=elapsed,
        )
    except OSError as exc:
        elapsed = round((time.monotonic() - start) * 1000, 1)
        # Missing IPv6 route is WARNING when IPv4 works; IPv4/Gateway failure is FAIL
        status = STATUS_WARN if family == socket.AF_INET6 else STATUS_FAIL
        return CheckResult(
            name=label,
            status=status,
            summary=f"Failed ({type(exc).__name__}: {exc})",
            latency_ms=elapsed,
        )


def _probe_udp_socket_creation() -> CheckResult:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.setblocking(False)
            s.bind(("0.0.0.0", 0))
            local_port = s.getsockname()[1]
        return CheckResult(
            name="UDP Socket Creation",
            status=STATUS_PASS,
            summary=f"IPv4 UDP socket bound cleanly (ephemeral port {local_port})",
        )
    except OSError as exc:
        return CheckResult(
            name="UDP Socket Creation",
            status=STATUS_FAIL,
            summary=f"Cannot create/bind IPv4 UDP socket: {exc}",
        )


def _probe_udp_dns_roundtrip(dns_targets: List[str], timeout: float = 2.5) -> CheckResult:
    """Tests bidirectional UDP by sending a DNS query and waiting for a real DNS UDP reply."""
    candidates = [d for d in dns_targets if ":" not in d and not d.startswith("127.")]
    for fallback in ("1.1.1.1", "8.8.8.8"):
        if fallback not in candidates:
            candidates.append(fallback)

    tx_id, query = _build_dns_query("discord.com")
    last_err = "Timed out waiting for UDP reply"
    for target in candidates[:3]:
        start = time.monotonic()
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(timeout)
                s.sendto(query, (target, 53))
                data, _ = s.recvfrom(512)
            elapsed = round((time.monotonic() - start) * 1000, 1)
            if len(data) >= 12 and struct.unpack("!H", data[:2])[0] == tx_id:
                return CheckResult(
                    name="UDP Port 53 Roundtrip",
                    status=STATUS_PASS,
                    summary=f"Bidirectional UDP verified via {target}:53",
                    latency_ms=elapsed,
                )
        except OSError as exc:
            last_err = f"{target}:53 -> {exc}"
    return CheckResult(
        name="UDP Port 53 Roundtrip",
        status=STATUS_FAIL,
        summary=f"Outbound UDP sent, but no UDP reply received ({last_err})",
    )


def _probe_udp_stun_roundtrip(timeout: float = 2.5) -> CheckResult:
    """
    Tests high-port ephemeral bidirectional UDP (mirrors Discord voice UDP discovery/media).
    Never assumes sendto() success implies recvfrom() works.
    """
    stun_hosts = [("stun.l.google.com", 19302), ("stun.cloudflare.com", 3478)]
    tx_id, req = _build_stun_binding_request()
    last_err = "No STUN UDP response"
    send_succeeded = False

    for host, port in stun_hosts:
        start = time.monotonic()
        try:
            infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_DGRAM)
            if not infos:
                continue
            addr = infos[0][4]
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(timeout)
                s.sendto(req, addr)
                send_succeeded = True
                data, _ = s.recvfrom(1024)
            elapsed = round((time.monotonic() - start) * 1000, 1)
            if len(data) >= 20 and data[8:20] == tx_id:
                return CheckResult(
                    name="High-Port UDP (STUN) Roundtrip",
                    status=STATUS_PASS,
                    summary=f"Bidirectional high-port UDP verified via {host}:{port}",
                    latency_ms=elapsed,
                )
        except OSError as exc:
            last_err = f"{host}:{port} -> {exc}"

    if send_succeeded:
        return CheckResult(
            name="High-Port UDP (STUN) Roundtrip",
            status=STATUS_FAIL,
            summary=f"UDP send succeeded, but recvfrom() timed out/failed ({last_err})",
        )
    return CheckResult(
        name="High-Port UDP (STUN) Roundtrip",
        status=STATUS_FAIL,
        summary=f"High-port UDP probe failed ({last_err})",
    )


# ==============================================================================
# DEPENDENCY INSPECTION
# ==============================================================================
def inspect_dependencies(
    find_ffmpeg_fn: Optional[Callable[[], Optional[str]]] = None,
    verify_ffmpeg_fn: Optional[Callable[[], Tuple[bool, str]]] = None,
    ensure_opus_fn: Optional[Callable[[], bool]] = None,
) -> Dict[str, CheckResult]:
    results: Dict[str, CheckResult] = {}

    # discord.py
    try:
        import discord
        results["discord.py"] = CheckResult("discord.py", STATUS_PASS, f"v{discord.__version__}")
    except Exception as exc:
        results["discord.py"] = CheckResult("discord.py", STATUS_FAIL, f"Import error: {exc}")

    # PyNaCl
    try:
        import nacl
        import nacl.secret
        results["PyNaCl"] = CheckResult("PyNaCl", STATUS_PASS, f"v{getattr(nacl, '__version__', 'installed')}")
    except Exception as exc:
        results["PyNaCl"] = CheckResult("PyNaCl", STATUS_FAIL, f"Missing/broken PyNaCl (required for voice): {exc}")

    # davey (required by discord.py 2.7+ for Discord DAVE E2EE voice)
    try:
        import davey
        proto_ver = getattr(davey, "DAVE_PROTOCOL_VERSION", "unknown")
        ver = getattr(davey, "__version__", "installed")
        results["davey"] = CheckResult("davey (DAVE E2EE)", STATUS_PASS, f"v{ver} (protocol v{proto_ver})")
    except ImportError:
        results["davey"] = CheckResult(
            "davey (DAVE E2EE)",
            STATUS_FAIL,
            "Not installed (discord.py 2.7+ requires davey for Discord DAVE voice E2EE)",
        )

    # libopus
    opus_ok = False
    if ensure_opus_fn:
        try:
            opus_ok = bool(ensure_opus_fn())
        except Exception:
            opus_ok = False
    else:
        try:
            import discord
            opus_ok = discord.opus.is_loaded()
            if not opus_ok:
                try:
                    opus_ok = bool(discord.opus._load_default())
                except Exception:
                    pass
            if not opus_ok and os.name != "nt":
                candidates = []
                found = ctypes.util.find_library("opus")
                if found:
                    candidates.append(found)
                candidates.extend([
                    "libopus.so.0",
                    "libopus.so",
                    "/usr/lib/x86_64-linux-gnu/libopus.so.0",
                    "/usr/lib/aarch64-linux-gnu/libopus.so.0",
                    "/usr/lib/libopus.so.0",
                    "/usr/local/lib/libopus.so.0",
                ])
                for cand in candidates:
                    try:
                        discord.opus.load_opus(cand)
                        if discord.opus.is_loaded():
                            opus_ok = True
                            break
                    except Exception:
                        continue
        except Exception:
            opus_ok = False
    results["libopus"] = CheckResult(
        "Opus Encoder (libopus)",
        STATUS_PASS if opus_ok else STATUS_FAIL,
        "Loaded and ready" if opus_ok else "Not loaded (install libopus0 / opus)",
    )

    # FFmpeg
    if verify_ffmpeg_fn:
        ff_ok, ff_detail = verify_ffmpeg_fn()
        results["ffmpeg"] = CheckResult(
            "FFmpeg",
            STATUS_PASS if ff_ok else STATUS_FAIL,
            f"Verified ({ff_detail})" if ff_ok else ff_detail,
        )
    else:
        exe = find_ffmpeg_fn() if find_ffmpeg_fn else shutil.which("ffmpeg")
        results["ffmpeg"] = CheckResult(
            "FFmpeg",
            STATUS_PASS if exe else STATUS_FAIL,
            f"Found ({exe})" if exe else "Not found in PATH or FFMPEG_PATH",
        )

    # yt-dlp
    try:
        import yt_dlp
        ver = getattr(getattr(yt_dlp, "version", None), "__version__", "installed")
        results["yt-dlp"] = CheckResult("yt-dlp", STATUS_PASS, f"v{ver}")
    except Exception as exc:
        results["yt-dlp"] = CheckResult("yt-dlp", STATUS_FAIL, f"Missing/error: {exc}")

    return results


# ==============================================================================
# AUTOMATIC TROUBLESHOOTING ENGINE
# ==============================================================================
def build_troubleshooting_advice(
    env: EnvironmentInfo,
    net: NetworkInfo,
    deps: Dict[str, CheckResult],
    last_voice_error: Optional[str] = None,
) -> List[TroubleshootingAdvice]:
    advice: List[TroubleshootingAdvice] = []

    # Dependency checks
    for key in ("PyNaCl", "davey", "libopus", "ffmpeg", "yt-dlp"):
        chk = deps.get(key)
        if chk and chk.status == STATUS_FAIL:
            install_hint = {
                "PyNaCl": "pip install 'PyNaCl>=1.5.0,<1.6.0' (and install libffi-dev/libsodium-dev if building from source)",
                "davey": "pip install 'davey>=0.1.0'",
                "libopus": "Ubuntu/Debian: sudo apt-get install -y libopus0 | RHEL/Alma: sudo dnf install -y opus",
                "ffmpeg": "Ubuntu/Debian: sudo apt-get install -y ffmpeg | or set FFMPEG_PATH in .env",
                "yt-dlp": "pip install -U yt-dlp",
            }.get(key, "Reinstall dependencies via requirements.txt")
            advice.append(
                TroubleshootingAdvice(
                    severity=STATUS_FAIL,
                    scope="Bot/Config" if key in ("PyNaCl", "davey", "yt-dlp") else "Root/Host Required",
                    issue=f"Dependency failure: {chk.name}",
                    cause=chk.summary,
                    solution=install_hint,
                )
            )

    # DNS / TCP Gateway checks
    if net.dns_check and net.dns_check.status == STATUS_FAIL:
        advice.append(
            TroubleshootingAdvice(
                severity=STATUS_FAIL,
                scope="Root/Host Required" if not env.is_container else "Provider/Hypervisor Required",
                issue="DNS resolution failed for Discord endpoints",
                cause="Container/VPS /etc/resolv.conf cannot resolve external domains.",
                solution="Check /etc/resolv.conf nameservers and outbound UDP/TCP port 53 access.",
            )
        )

    if net.tcp_gateway_check and net.tcp_gateway_check.status == STATUS_FAIL:
        advice.append(
            TroubleshootingAdvice(
                severity=STATUS_FAIL,
                scope="Provider/Hypervisor Required" if env.is_container else "Root/Host Required",
                issue="Outbound HTTPS/WSS TCP (port 443) to Discord Gateway failed",
                cause="Firewall, NAT, or upstream network policy is blocking outbound TCP 443.",
                solution="Verify outbound TCP 443 connectivity and default gateway routing.",
            )
        )

    # Bidirectional UDP diagnosis (critical for Discord Voice!)
    udp_dns_fail = net.udp_dns_roundtrip_check and net.udp_dns_roundtrip_check.status == STATUS_FAIL
    udp_stun_fail = net.udp_stun_roundtrip_check and net.udp_stun_roundtrip_check.status == STATUS_FAIL

    if net.udp_socket_check and net.udp_socket_check.status == STATUS_FAIL:
        advice.append(
            TroubleshootingAdvice(
                severity=STATUS_FAIL,
                scope="Provider/Hypervisor Required",
                issue="Kernel denied IPv4 UDP socket creation",
                cause=f"Restricted network capabilities inside {env.hosting_environment}.",
                solution="Request UDP socket support from your hosting provider or container administrator.",
            )
        )
    elif udp_stun_fail or udp_dns_fail:
        if "pterodactyl" in env.hosting_environment.lower() or "pelican" in env.hosting_environment.lower():
            advice.append(
                TroubleshootingAdvice(
                    severity=STATUS_FAIL,
                    scope="Provider/Hypervisor Required",
                    issue="Outbound high-port UDP responses are blocked/dropped",
                    cause="Pterodactyl/Pelican host firewall, Docker bridge NAT, or VPS provider drops return UDP packets for voice discovery.",
                    solution="Ask your host to permit established/related outbound UDP traffic (ephemeral ports 50000-65535) or test Docker host/bridge UDP forwarding.",
                )
            )
        elif "docker" in env.container_runtime.lower() or "podman" in env.container_runtime.lower() or "kubernetes" in env.container_runtime.lower():
            advice.append(
                TroubleshootingAdvice(
                    severity=STATUS_FAIL,
                    scope="Root/Host Required",
                    issue="Container UDP return traffic timed out",
                    cause="Container NAT/masquerade or host firewall is dropping return UDP datagrams.",
                    solution="Ensure container has outbound UDP + conntrack ESTABLISHED,RELATED allowed on the host, or test '--network=host' if permitted.",
                )
            )
        elif "lxc" in env.virtualization.lower() or "openvz" in env.virtualization.lower():
            advice.append(
                TroubleshootingAdvice(
                    severity=STATUS_FAIL,
                    scope="Provider/Hypervisor Required",
                    issue="Container/VPS UDP roundtrip blocked",
                    cause=f"{env.virtualization} host bridge/firewall or provider anti-DDoS policy is filtering high-port UDP replies.",
                    solution="On Proxmox/LXC or OpenVZ, the host node administrator must allow outbound UDP and conntrack ESTABLISHED,RELATED return packets.",
                )
            )
        else:
            advice.append(
                TroubleshootingAdvice(
                    severity=STATUS_FAIL,
                    scope="Root/Host Required",
                    issue="Outbound UDP send succeeded but UDP reply timed out",
                    cause="Local firewall (UFW/iptables/nftables/firewalld) or VPS provider edge firewall is blocking UDP return packets.",
                    solution="Verify stateful conntrack (ESTABLISHED,RELATED) and allow outbound UDP on high ports (Discord Voice uses dynamic UDP endpoints & ports).",
                )
            )

    # IPv6 partial connectivity warning
    if net.ipv6_check and net.ipv6_check.status == STATUS_WARN and env.can_bind_ipv6:
        advice.append(
            TroubleshootingAdvice(
                severity=STATUS_WARN,
                scope="Bot/Config",
                issue="IPv6 interface exists but IPv6 outbound connectivity failed",
                cause="VPS/container has an unrouted IPv6 address, which can slow down DNS/HTTP connections.",
                solution="Keep YTDLP_FORCE_IPV4=true in .env; Discord voice UDP already uses IPv4.",
            )
        )

    # Last voice error pattern matching
    if last_voice_error:
        low = last_voice_error.lower()
        if "4017" in low or "dave" in low or "e2ee" in low:
            advice.append(
                TroubleshootingAdvice(
                    severity=STATUS_FAIL,
                    scope="Bot/Config",
                    issue="Discord Voice rejected connection with DAVE E2EE error (4017)",
                    cause="Discord requires DAVE E2EE protocol support (`davey` + `discord.py >= 2.7`).",
                    solution="Ensure `davey>=0.1.0` and `discord.py[voice]>=2.7.0` are installed in the active .venv.",
                )
            )
        elif "4006" in low:
            advice.append(
                TroubleshootingAdvice(
                    severity=STATUS_WARN,
                    scope="Bot/Config",
                    issue="Discord Voice session invalidated (Close Code 4006)",
                    cause="Race condition or stale voice session ID during rapid reconnect/channel move.",
                    solution="Automatic voice recovery will clean up the stale VoiceClient and perform a fresh handshake.",
                )
            )
        elif "ip discovery" in low or "timeout" in low:
            advice.append(
                TroubleshootingAdvice(
                    severity=STATUS_FAIL,
                    scope="Provider/Hypervisor Required" if env.is_container else "Root/Host Required",
                    issue="Voice handshake timed out (likely during UDP IP discovery or Voice WS)",
                    cause="Outbound UDP return packets or Voice WebSocket handshake blocked by firewall/NAT/provider.",
                    solution="Inspect the UDP STUN roundtrip result above; if FAIL, UDP return packets are blocked upstream.",
                )
            )

    if not advice:
        advice.append(
            TroubleshootingAdvice(
                severity="INFO",
                scope="Bot/Config",
                issue="No infrastructure or dependency faults detected",
                cause="DNS, TCP 443, bidirectional UDP, FFmpeg, Opus, PyNaCl, and davey all passed.",
                solution="If a channel still fails, verify Discord Voice channel permissions (View/Connect/Speak) and Bot Intent/Region status.",
            )
        )

    return advice


# ==============================================================================
# MAIN DIAGNOSTIC RUNNER
# ==============================================================================
async def run_full_diagnostics(
    *,
    deep_network_check: bool = True,
    mask_private_ips: bool = True,
    find_ffmpeg_fn: Optional[Callable[[], Optional[str]]] = None,
    verify_ffmpeg_fn: Optional[Callable[[], Tuple[bool, str]]] = None,
    ensure_opus_fn: Optional[Callable[[], bool]] = None,
    discord_info: Optional[Dict[str, Any]] = None,
    music_info: Optional[Dict[str, Any]] = None,
    last_voice_error: Optional[str] = None,
) -> DiagnosticReport:
    loop = asyncio.get_running_loop()

    def _collect_sync() -> Tuple[EnvironmentInfo, NetworkInfo, Dict[str, CheckResult]]:
        env = detect_environment()
        net = NetworkInfo()

        if platform.system() == "Linux":
            ifaces, gw4, gw6 = _inspect_linux_interfaces_and_routes(mask_ips=mask_private_ips)
            net.interfaces = ifaces
            net.default_gateway_v4 = gw4
            net.default_gateway_v6 = gw6
        else:
            net.interfaces = [f"{platform.system()} Host Interface" if mask_private_ips else f"{platform.node()} ({platform.system()})"]
            net.default_gateway_v4 = "OS Managed"
            net.default_gateway_v6 = "OS Managed"

        net.dns_servers = _inspect_dns_servers(mask_ips=mask_private_ips)
        net.firewall_status = _inspect_firewall_readonly(env)

        net.dns_check = _probe_dns_sync("gateway.discord.gg")
        net.udp_socket_check = _probe_udp_socket_creation()

        if deep_network_check:
            net.tcp_gateway_check = _probe_tcp_sync("gateway.discord.gg", 443, socket.AF_INET, "TCP Gateway (443)")
            net.ipv4_check = _probe_tcp_sync("discord.com", 443, socket.AF_INET, "IPv4 HTTPS")
            net.ipv6_check = _probe_tcp_sync("discord.com", 443, socket.AF_INET6, "IPv6 HTTPS")
            net.udp_dns_roundtrip_check = _probe_udp_dns_roundtrip(net.dns_servers)
            net.udp_stun_roundtrip_check = _probe_udp_stun_roundtrip()

            if (
                net.udp_socket_check.status == STATUS_PASS
                and net.tcp_gateway_check.status == STATUS_PASS
                and net.udp_stun_roundtrip_check.status == STATUS_FAIL
            ):
                net.upstream_udp_restriction = "LIKELY BLOCKED (TCP 443 OK, High-Port UDP reply timed out)"
            elif net.udp_stun_roundtrip_check.status == STATUS_PASS:
                net.upstream_udp_restriction = "None Detected (Bidirectional UDP verified)"
            else:
                net.upstream_udp_restriction = "Inconclusive / Network Restricted"
        else:
            net.upstream_udp_restriction = "Skipped (run with deep_check=True to probe UDP roundtrip)"

        deps = inspect_dependencies(
            find_ffmpeg_fn=find_ffmpeg_fn,
            verify_ffmpeg_fn=verify_ffmpeg_fn,
            ensure_opus_fn=ensure_opus_fn,
        )
        return env, net, deps

    env, net, deps = await loop.run_in_executor(None, _collect_sync)
    advice = build_troubleshooting_advice(env, net, deps, last_voice_error=last_voice_error)

    statuses = [c.status for c in deps.values()]
    for chk in (
        net.dns_check,
        net.tcp_gateway_check,
        net.ipv4_check,
        net.udp_socket_check,
        net.udp_dns_roundtrip_check,
        net.udp_stun_roundtrip_check,
    ):
        if chk is not None:
            statuses.append(chk.status)

    if STATUS_FAIL in statuses:
        overall = STATUS_FAIL
    elif STATUS_WARN in statuses or (net.ipv6_check and net.ipv6_check.status == STATUS_WARN):
        overall = STATUS_WARN
    else:
        overall = STATUS_PASS

    return DiagnosticReport(
        generated_at=time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
        environment=env,
        network=net,
        dependencies=deps,
        discord_info=discord_info or {},
        music_info=music_info or {},
        advice=advice,
        overall_status=overall,
    )


def format_report_text(report: DiagnosticReport) -> str:
    """Formats a sanitized, shareable diagnostic text report with zero secrets."""
    env = report.environment
    net = report.network
    lines = [
        "====================================================================",
        f"DISCORD MUSIC BOT DIAGNOSTIC REPORT ({report.overall_status})",
        f"Generated: {report.generated_at}",
        "====================================================================",
        "",
        "[SYSTEM]",
        f"OS / Kernel        : {env.os_name} {env.os_version} ({env.kernel})",
        f"Architecture       : {env.architecture}",
        f"Python Version     : {env.python_version}",
        f"Virtualization     : {env.virtualization}",
        f"Container Runtime  : {env.container_runtime}",
        f"Hosting Environment: {env.hosting_environment}",
        f"Privileges         : {'root' if env.is_root else 'non-root'}",
        "",
        "[NETWORK]",
        f"Interfaces         : {', '.join(net.interfaces) if net.interfaces else 'N/A'}",
        f"Gateway (IPv4/v6)  : {net.default_gateway_v4} | {net.default_gateway_v6}",
        f"DNS Servers        : {', '.join(net.dns_servers) if net.dns_servers else 'OS Default'}",
        f"Firewall           : {net.firewall_status}",
        f"Upstream UDP Check : {net.upstream_udp_restriction}",
    ]
    for chk in (
        net.dns_check,
        net.tcp_gateway_check,
        net.ipv4_check,
        net.ipv6_check,
        net.udp_socket_check,
        net.udp_dns_roundtrip_check,
        net.udp_stun_roundtrip_check,
    ):
        if chk:
            lat = f" ({chk.latency_ms} ms)" if chk.latency_ms is not None else ""
            lines.append(f"  [{chk.status}] {chk.name}: {chk.summary}{lat}")

    lines.extend(["", "[DEPENDENCIES]"])
    for dep in report.dependencies.values():
        lines.append(f"  [{dep.status}] {dep.name}: {dep.summary}")

    if report.discord_info:
        lines.extend(["", "[DISCORD]"])
        for k, v in report.discord_info.items():
            lines.append(f"  {k}: {v}")

    if report.music_info:
        lines.extend(["", "[MUSIC]"])
        for k, v in report.music_info.items():
            lines.append(f"  {k}: {v}")

    lines.extend(["", "[TROUBLESHOOTING & RECOMMENDATIONS]"])
    for idx, item in enumerate(report.advice, 1):
        lines.append(f"  {idx}. [{item.severity}] ({item.scope}) {item.issue}")
        lines.append(f"     Cause   : {item.cause}")
        lines.append(f"     Solution: {item.solution}")

    return "\n".join(lines)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Discord Music Bot Universal Network & Voice Diagnostics")
    parser.add_argument("--quick", action="store_true", help="Skip live TCP/UDP/STUN network probes")
    parser.add_argument("--unmask", action="store_true", help="Show full local IP/gateway addresses in CLI output")
    args = parser.parse_args()

    rep = asyncio.run(
        run_full_diagnostics(
            deep_network_check=not args.quick,
            mask_private_ips=not args.unmask,
        )
    )
    print(format_report_text(rep))
    sys.exit(0 if rep.overall_status != STATUS_FAIL else 1)
