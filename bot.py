"""
==============================================================================
HIGH-FIDELITY DISCORD MUSIC BOT (CLEAN SINGLE-FILE EDITION)
Developer: Gamer Aditya
==============================================================================
Clean, fast, self-bootstrapping Discord Music Bot for Windows, Linux VPS,
Docker, and Pterodactyl/Pelican containers (Python 3.10 - 3.14).
==============================================================================
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import ctypes.util
import glob
import html
import importlib.metadata as importlib_md
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import platform
import random
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urlparse


# ==============================================================================
# 1. AUTO-BOOTSTRAP DEPENDENCIES (WITH PEP 668 .VENV FALLBACK)
# ==============================================================================
BASE_DIR = Path(__file__).resolve().parent
_ENV_PATH = BASE_DIR / ".env"
LOGS_DIR = BASE_DIR / "logs"
FAV_FILE = BASE_DIR / ".dmb_favorites.json"

_REQUIRED_IMPORTS: Tuple[Tuple[str, str], ...] = (
    ("discord", "discord.py[voice]>=2.5.0,<3.0.0"),
    ("yt_dlp", "yt-dlp[default]>=2025.1.1"),
    ("aiohttp", "aiohttp>=3.9.0,<4.0.0"),
    ("nacl", "PyNaCl>=1.5.0,<1.6.0"),
    ("davey", "davey>=0.2.1"),
    ("dotenv", "python-dotenv>=1.0.0,<2.0.0"),
)


def _has_system_ffmpeg_quick() -> bool:
    env_ff = (os.getenv("FFMPEG_PATH") or "").strip().strip('"').strip("'")
    if env_ff and Path(env_ff).exists():
        return True
    if shutil.which("ffmpeg"):
        return True
    for p in ("/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/bin/ffmpeg"):
        if os.path.isfile(p):
            return True
    return False


def _ensure_runtime_dependencies() -> None:
    if "--no-auto-install" in sys.argv or os.getenv("AUTO_INSTALL_DEPS", "true").strip().lower() == "false":
        return

    missing_specs: List[str] = []
    for mod_name, pkg_spec in _REQUIRED_IMPORTS:
        try:
            __import__(mod_name)
        except ImportError:
            missing_specs.append(pkg_spec)

    if "davey>=0.2.1" not in missing_specs:
        try:
            dv = importlib_md.version("davey")
            dv_nums = tuple(int(x) for x in re.findall(r"\d+", dv)[:3])
            if dv_nums and dv_nums < (0, 2, 1):
                missing_specs.append("davey>=0.2.1")
        except Exception:
            pass

    if not _has_system_ffmpeg_quick():
        # Only install bundled imageio-ffmpeg if system ffmpeg is absent and enough disk space (>200MB) is free
        try:
            __import__("imageio_ffmpeg")
        except ImportError:
            try:
                free_mb = shutil.disk_usage(str(BASE_DIR)).free // (1024 * 1024)
            except OSError:
                free_mb = 0
            if free_mb >= 200:
                missing_specs.append("imageio-ffmpeg>=0.5.1")

    if sys.version_info >= (3, 13):
        try:
            __import__("audioop")
        except ImportError:
            missing_specs.append("audioop-lts>=0.2.1")

    if not missing_specs:
        return

    print(f"[AUTO-CONFIG] Installing/updating dependencies: {', '.join(missing_specs)}", flush=True)
    req_file = BASE_DIR / "requirements.txt"
    install_target = ["-r", str(req_file)] if req_file.is_file() else missing_specs
    commands_to_try = [
        [sys.executable, "-m", "pip", "install", "--quiet", "--no-cache-dir", "--break-system-packages", "--ignore-installed", *install_target],
        [sys.executable, "-m", "pip", "install", "--quiet", "--no-cache-dir", "--upgrade", *missing_specs],
    ]
    out = ""
    for cmd in commands_to_try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        out = proc.stdout or ""
        if proc.returncode == 0:
            print("[AUTO-CONFIG] Dependencies installed successfully.", flush=True)
            return

    venv_dir = BASE_DIR / ".venv"
    venv_py = venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python3")
    if "externally-managed-environment" in out.lower() or not venv_py.is_file():
        if sys.prefix == sys.base_prefix:
            print("[AUTO-CONFIG] Creating isolated virtual environment (.venv)...", flush=True)
            mk = subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            if mk.returncode == 0 and venv_py.is_file():
                install_cmd = [str(venv_py), "-m", "pip", "install", "--quiet", *install_target]
                ins = subprocess.run(install_cmd)
                if ins.returncode == 0:
                    print("[AUTO-CONFIG] Restarting inside .venv...", flush=True)
                    os.execv(str(venv_py), [str(venv_py), str(Path(__file__).resolve()), *sys.argv[1:]])

    print(f"[ERROR] Dependency installation failed:\n{out[-600:]}", file=sys.stderr, flush=True)
    print("Run manually: pip install -r requirements.txt --break-system-packages --ignore-installed", file=sys.stderr, flush=True)
    sys.exit(1)


if "--help" not in sys.argv and "-h" not in sys.argv:
    _ensure_runtime_dependencies()

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv
import yt_dlp


# ==============================================================================
# 2. CLEAN CONFIGURATION (.ENV: TOKEN, FOOTER, SPOTIFY ONLY)
# ==============================================================================
DEFAULT_ENV_TEMPLATE = """# Discord Bot Token (https://discord.com/developers/applications)
DISCORD_TOKEN=""

# Optional Embed Footer (leave blank for clean Discord messages)
FOOTER_TEXT=""

# Optional Spotify API Credentials (leave blank to use built-in public fallback)
SPOTIFY_CLIENT_ID=""
SPOTIFY_CLIENT_SECRET=""
"""

COMMAND_PREFIX = "/"
DEFAULT_VOLUME = 0.5
MAX_QUEUE = 250
IDLE_DISCONNECT_SECONDS = 120
YTDLP_SOCKET_TIMEOUT = 15
YTDLP_SEARCH_FALLBACK = True
YTDLP_FORCE_IPV4 = True
YTDLP_REMOTE_EJS = True


def _ensure_env_file_exists() -> None:
    if _ENV_PATH.is_file():
        return
    try:
        example_path = BASE_DIR / ".env.example"
        if example_path.is_file():
            shutil.copy2(example_path, _ENV_PATH)
        else:
            _ENV_PATH.write_text(DEFAULT_ENV_TEMPLATE, encoding="utf-8")
        if os.name != "nt":
            os.chmod(_ENV_PATH, 0o600)
    except OSError:
        pass


_ensure_env_file_exists()
if _ENV_PATH.is_file():
    load_dotenv(dotenv_path=_ENV_PATH, interpolate=False)
else:
    load_dotenv(interpolate=False)


def _clean_env_val(raw: str) -> str:
    val = (raw or "").strip()
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        val = val[1:-1]
    return val


DISCORD_TOKEN = ""
FOOTER_TEXT = ""
SPOTIFY_CLIENT_ID = ""
SPOTIFY_CLIENT_SECRET = ""


def _load_runtime_config() -> None:
    global DISCORD_TOKEN, FOOTER_TEXT, SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET
    if _ENV_PATH.is_file():
        load_dotenv(dotenv_path=_ENV_PATH, override=True, interpolate=False)
    DISCORD_TOKEN = _clean_env_val(os.getenv("DISCORD_TOKEN", ""))
    FOOTER_TEXT = _clean_env_val(os.getenv("FOOTER_TEXT", ""))
    SPOTIFY_CLIENT_ID = _clean_env_val(os.getenv("SPOTIFY_CLIENT_ID", ""))
    SPOTIFY_CLIENT_SECRET = _clean_env_val(os.getenv("SPOTIFY_CLIENT_SECRET", ""))


_load_runtime_config()


def _safe_env_read_dict(env_path: Path) -> Dict[str, str]:
    data: Dict[str, str] = {}
    if not env_path.is_file():
        return data
    for raw in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        k, v = line.split("=", 1)
        data[k.strip()] = _clean_env_val(v)
    return data


def _write_clean_env(updates: Dict[str, str]) -> None:
    cur = _safe_env_read_dict(_ENV_PATH)
    cur.update(updates)

    def _esc(val: str) -> str:
        return (val or "").replace("\r", "").replace("\n", "").replace("\\", "\\\\").replace('"', '\\"')

    content = (
        "# Discord Bot Token (https://discord.com/developers/applications)\n"
        f'DISCORD_TOKEN="{_esc(cur.get("DISCORD_TOKEN", ""))}"\n\n'
        "# Optional Embed Footer (leave blank for clean Discord messages)\n"
        f'FOOTER_TEXT="{_esc(cur.get("FOOTER_TEXT", ""))}"\n\n'
        "# Optional Spotify API Credentials (leave blank to use built-in public fallback)\n"
        f'SPOTIFY_CLIENT_ID="{_esc(cur.get("SPOTIFY_CLIENT_ID", ""))}"\n'
        f'SPOTIFY_CLIENT_SECRET="{_esc(cur.get("SPOTIFY_CLIENT_SECRET", ""))}"\n'
    )
    _ENV_PATH.write_text(content, encoding="utf-8")
    if os.name != "nt":
        os.chmod(_ENV_PATH, 0o600)
    _load_runtime_config()


# ==============================================================================
# 3. LOGGING (WITH SECRET REDACTION)
# ==============================================================================
class SecretRedactingFilter(logging.Filter):
    SENSITIVE_ENV_KEYS = ("DISCORD_TOKEN", "SPOTIFY_CLIENT_SECRET")

    def __init__(self):
        super().__init__()
        self._bot_token_re = re.compile(r"\b[MN][A-Za-z\d_-]{20,}\.[A-Za-z\d_-]{4,}\.[A-Za-z\d_-]{20,}\b")
        self._bearer_re = re.compile(r"(Bearer\s+)[A-Za-z0-9._-]+", re.IGNORECASE)

    def redact_text(self, text: str) -> str:
        if not text:
            return text
        for key in self.SENSITIVE_ENV_KEYS:
            secret = _clean_env_val(os.getenv(key, ""))
            if secret and len(secret) >= 6:
                text = text.replace(secret, "[REDACTED]")
        text = self._bot_token_re.sub("[REDACTED_DISCORD_TOKEN]", text)
        text = self._bearer_re.sub(r"\1[REDACTED]", text)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            redacted = self.redact_text(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
        except Exception:
            pass
        return True


_REDACTOR = SecretRedactingFilter()


def setup_logging(log_level: str = "INFO") -> logging.Logger:
    level = getattr(logging, log_level.upper(), logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    for existing in list(root_logger.handlers):
        root_logger.removeHandler(existing)

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(fmt)
    stream_handler.addFilter(_REDACTOR)
    root_logger.addHandler(stream_handler)

    try:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        app_handler = RotatingFileHandler(LOGS_DIR / "bot.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
        app_handler.setFormatter(fmt)
        app_handler.addFilter(_REDACTOR)
        root_logger.addHandler(app_handler)
    except OSError:
        pass

    logging.getLogger("discord.http").setLevel(logging.WARNING)
    logging.getLogger("discord.gateway").setLevel(logging.INFO)
    logging.getLogger("discord.voice_state").setLevel(logging.WARNING)
    logging.getLogger("musicbot.voice").setLevel(logging.INFO)
    return logging.getLogger("musicbot")


logger = setup_logging()
voice_logger = logging.getLogger("musicbot.voice")


# ==============================================================================
# 4. VOICE CONNECTION MANAGER (DAVE E2EE PATCH + PTERODACTYL / VPS RECOVERY)
# ==============================================================================
class VoiceConnectionFailure(Exception):
    def __init__(self, message: str, *, permanent: bool = False, stage: str = "unknown", close_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.permanent = permanent
        self.stage = stage
        self.close_code = close_code


@dataclass
class VoiceTelemetry:
    guild_id: int
    channel_id: Optional[int] = None
    channel_name: str = ""
    stage: str = "idle"
    last_error: str = ""
    last_close_code: Optional[int] = None

    def record_error(self, message: str, stage: str = "", close_code: Optional[int] = None) -> None:
        self.last_error = message[:300]
        if stage:
            self.stage = stage
        if close_code is not None:
            self.last_close_code = close_code


class DiagnosticVoiceClient(discord.VoiceClient):
    """VoiceClient with DAVE E2EE prepare/execute transition fix for audible playback."""

    def __init__(self, client: discord.Client, channel: discord.abc.Connectable) -> None:
        vm = getattr(client, "_voice_manager", None)
        self._diag_telemetry: Optional[VoiceTelemetry] = vm.get_telemetry(channel.guild.id) if vm else None
        if self._diag_telemetry:
            self._diag_telemetry.channel_id = getattr(channel, "id", None)
            self._diag_telemetry.channel_name = getattr(channel, "name", "")
            self._diag_telemetry.stage = "initializing"
        super().__init__(client, channel)

    def create_connection_state(self):
        from discord.voice_state import ConnectionFlowState, VoiceConnectionState

        class _DavePatchedVoiceConnectionState(VoiceConnectionState):
            """Applies DAVE E2EE transitions and prevents stale voice_state_cleared deadlocks."""

            def __init__(self, voice_client: discord.VoiceClient, *, hook: Any = None) -> None:
                super().__init__(voice_client, hook=hook)
                self._prepared_dave_transitions: set[int] = set()
                self._target_self_deaf: bool = True
                self._target_self_mute: bool = False

            async def connect(
                self, *, reconnect: bool, timeout: float, self_deaf: bool, self_mute: bool, resume: bool, wait: bool = True
            ) -> None:
                self._target_self_deaf = self_deaf
                self._target_self_mute = self_mute
                await super().connect(
                    reconnect=reconnect,
                    timeout=timeout,
                    self_deaf=self_deaf,
                    self_mute=self_mute,
                    resume=resume,
                    wait=wait,
                )

            async def disconnect(self, *, force: bool = True, cleanup: bool = True, wait: bool = False) -> None:
                # Never block 30s waiting for a disconnect confirmation if Discord already has no voice state for us
                if wait:
                    guild = getattr(self.voice_client, "guild", None)
                    if not (guild and guild.me and guild.me.voice):
                        wait = False
                await super().disconnect(force=force, cleanup=cleanup, wait=wait)

            async def _connect_websocket(self, resume: bool):
                tel = getattr(self.voice_client, "_diag_telemetry", None)
                if tel:
                    tel.stage = "websocket_connecting"
                voice_logger.info("Connecting Voice WS guild=%s endpoint=%s", getattr(self.voice_client.guild, "id", "?"), self.endpoint)
                ws = await super()._connect_websocket(resume)
                if tel:
                    tel.stage = "websocket_connected"
                return ws

            async def voice_state_update(self, data: Dict[str, Any]) -> None:
                channel_id = data.get("channel_id")
                if channel_id is None and self.state in (
                    ConnectionFlowState.set_guild_voice_state,
                    ConnectionFlowState.got_voice_state_update,
                    ConnectionFlowState.got_voice_server_update,
                ):
                    # Stale clear from a prior voice session arrived mid-handshake:
                    # do NOT call disconnect() (which sends OP 4 channel=None back to Discord
                    # and stalls the handshake at voice_state_cleared).
                    self._disconnected.set()
                    self._expecting_disconnect = False
                    voice_logger.debug(
                        "Ignored stale channel_id=None mid-handshake (state=%s) guild=%s",
                        self.state,
                        getattr(self.voice_client.guild, "id", "?"),
                    )
                    if self.state is ConnectionFlowState.set_guild_voice_state:
                        try:
                            await self._voice_connect(
                                self_deaf=self._target_self_deaf,
                                self_mute=self._target_self_mute,
                            )
                        except Exception as exc:
                            voice_logger.debug("Re-issuing _voice_connect after stale clear failed: %s", exc)
                    return
                await super().voice_state_update(data)

            @property
            def can_encrypt(self) -> bool:
                if self.dave_protocol_version == 0 or self.dave_session is None:
                    return False
                if hasattr(self.dave_session, "can_encrypt"):
                    return bool(self.dave_session.can_encrypt)
                return bool(self.dave_session.ready)

            async def _execute_transition(self, transition_id: int) -> None:
                target_ver = self.dave_pending_transitions.get(transition_id)
                if self.dave_session is not None and target_ver is not None:
                    if transition_id not in self._prepared_dave_transitions and hasattr(self.dave_session, "prepare_transition"):
                        try:
                            self.dave_session.prepare_transition(transition_id, target_ver)
                            self._prepared_dave_transitions.add(transition_id)
                        except Exception as exc:
                            voice_logger.debug("DAVE prepare_transition(%s) skipped: %s", transition_id, exc)
                await super()._execute_transition(transition_id)
                if self.dave_session is not None and hasattr(self.dave_session, "execute_transition"):
                    try:
                        self.dave_session.execute_transition(transition_id)
                    except Exception as exc:
                        voice_logger.debug("DAVE execute_transition(%s) error: %s", transition_id, exc)
                self._prepared_dave_transitions.discard(transition_id)

        return _DavePatchedVoiceConnectionState(self, hook=self._voice_ws_hook)

    async def on_voice_state_update(self, data: Dict[str, Any]) -> None:
        ch_id = data.get("channel_id")
        if self._diag_telemetry:
            self._diag_telemetry.stage = "voice_state_cleared" if ch_id is None else "got_voice_state_update"
        voice_logger.info("Gateway VOICE_STATE_UPDATE guild=%s channel=%s", self.guild.id, ch_id)
        await super().on_voice_state_update(data)

    async def on_voice_server_update(self, data: Dict[str, Any]) -> None:
        endpoint = data.get("endpoint") or ""
        if self._diag_telemetry:
            self._diag_telemetry.stage = "got_voice_server_update"
        voice_logger.info("Gateway VOICE_SERVER_UPDATE guild=%s endpoint=%s", self.guild.id, endpoint or "<awaiting>")
        await super().on_voice_server_update(data)

    async def _voice_ws_hook(self, ws: Any, msg: Dict[str, Any]) -> None:
        op = msg.get("op")
        data = msg.get("d") or {}

        if op == getattr(ws, "DAVE_PREPARE_TRANSITION", 21):
            tid = int(data.get("transition_id", 0))
            ver = int(data.get("protocol_version", 0))
            conn = getattr(self, "_connection", None)
            sess = getattr(conn, "dave_session", None) if conn else None
            if tid != 0 and sess is not None and hasattr(sess, "prepare_transition"):
                try:
                    sess.prepare_transition(tid, ver)
                    if hasattr(conn, "_prepared_dave_transitions"):
                        conn._prepared_dave_transitions.add(tid)
                except Exception as exc:
                    voice_logger.debug("DAVE hook prepare_transition(%s, %s) failed: %s", tid, ver, exc)

        if not self._diag_telemetry:
            return
        if op == ws.READY:
            self._diag_telemetry.stage = "udp_ip_discovery"
            voice_logger.info("Voice WS READY guild=%s port=%s (starting UDP IP discovery)", self.guild.id, data.get("port"))
        elif op == ws.SESSION_DESCRIPTION or op == ws.RESUMED:
            self._diag_telemetry.stage = "connected"
            voice_logger.info("Voice connected guild=%s dave_v=%s", self.guild.id, data.get("dave_protocol_version", 0))


def classify_voice_error(exc: Exception, stage: str = "unknown") -> VoiceConnectionFailure:
    raw = str(exc).strip()
    low = raw.lower()
    if isinstance(exc, VoiceConnectionFailure):
        return exc
    if isinstance(exc, discord.ConnectionClosed):
        code = getattr(exc, "code", None)
        if code == 4017:
            return VoiceConnectionFailure("Discord requires DAVE E2EE (`davey>=0.2.1` + `discord.py>=2.5.0`).", permanent=True, stage=stage, close_code=code)
        if code == 4021:
            return VoiceConnectionFailure("Voice connection rate-limited by Discord. Wait a moment before reconnecting.", permanent=True, stage=stage, close_code=code)
        if code == 4006:
            return VoiceConnectionFailure("Voice session invalidated (4006). Retrying...", permanent=False, stage=stage, close_code=code)
        return VoiceConnectionFailure(f"Voice WebSocket closed (code {code}).", permanent=False, stage=stage, close_code=code)
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return VoiceConnectionFailure(f"Voice connection timed out at `{stage}`. Retrying...", permanent=False, stage=stage)
    if isinstance(exc, discord.ClientException):
        if "already connected" in low:
            return VoiceConnectionFailure("Cleaning up stale voice session...", permanent=False, stage=stage)
        return VoiceConnectionFailure(raw[:220], permanent=True, stage=stage)
    if "pynacl" in low:
        return VoiceConnectionFailure("PyNaCl library is missing (required for Discord voice).", permanent=True, stage=stage)
    if "davey" in low:
        return VoiceConnectionFailure("davey library is missing (required for Discord DAVE E2EE voice).", permanent=True, stage=stage)
    return VoiceConnectionFailure(f"Voice connection error ({type(exc).__name__}): {raw[:180]}", permanent=False, stage=stage)


class VoiceConnectionManager:
    def __init__(self, bot_ref: discord.Client, ensure_opus_fn: Callable[[], bool]) -> None:
        self.bot = bot_ref
        self.ensure_opus_fn = ensure_opus_fn
        self._connect_locks: Dict[int, asyncio.Lock] = {}
        self._telemetry: Dict[int, VoiceTelemetry] = {}
        self._recovery_tasks: Dict[int, asyncio.Task] = {}
        self._intentional_disconnects: set[int] = set()

    def get_lock(self, guild_id: int) -> asyncio.Lock:
        if guild_id not in self._connect_locks:
            self._connect_locks[guild_id] = asyncio.Lock()
        return self._connect_locks[guild_id]

    def get_telemetry(self, guild_id: int) -> VoiceTelemetry:
        if guild_id not in self._telemetry:
            self._telemetry[guild_id] = VoiceTelemetry(guild_id=guild_id)
        return self._telemetry[guild_id]

    def mark_intentional_disconnect(self, guild_id: int) -> None:
        self._intentional_disconnects.add(guild_id)
        self.cancel_recovery(guild_id)

    def consume_intentional_disconnect(self, guild_id: int) -> bool:
        if guild_id in self._intentional_disconnects:
            self._intentional_disconnects.discard(guild_id)
            return True
        return False

    def cancel_recovery(self, guild_id: int) -> None:
        task = self._recovery_tasks.pop(guild_id, None)
        if task and not task.done():
            task.cancel()

    async def _cleanup_stale_voice(self, guild: discord.Guild) -> None:
        voice = guild.voice_client
        if voice is not None:
            try:
                await asyncio.wait_for(voice.disconnect(force=True), timeout=5.0)
            except Exception:
                try:
                    voice.cleanup()
                except Exception:
                    pass
        # Clear any lingering/ghost Gateway voice state before starting a fresh connect
        if guild.me and guild.me.voice:
            try:
                await asyncio.wait_for(guild.change_voice_state(channel=None), timeout=3.0)
            except Exception:
                pass
            for _ in range(30):
                if not guild.me or not guild.me.voice:
                    break
                await asyncio.sleep(0.1)
        await asyncio.sleep(0.25)

    async def ensure_connected(
        self,
        guild: discord.Guild,
        target_channel: discord.VoiceChannel | discord.StageChannel,
        *,
        timeout: float = 25.0,
        max_attempts: int = 3,
    ) -> discord.VoiceClient:
        lock = self.get_lock(guild.id)
        async with lock:
            telemetry = self.get_telemetry(guild.id)
            perms = target_channel.permissions_for(guild.me)
            if not perms.view_channel or not perms.connect:
                raise VoiceConnectionFailure(f"Missing permission to view or join **{target_channel.name}**.", permanent=True, stage="permissions")
            if not perms.speak:
                raise VoiceConnectionFailure(f"Missing **Speak** permission in **{target_channel.name}**.", permanent=True, stage="permissions")
            if not self.ensure_opus_fn():
                raise VoiceConnectionFailure("Opus audio encoder (`libopus`) could not be loaded.", permanent=True, stage="opus_check")

            voice = guild.voice_client
            if voice is not None:
                if voice.is_connected():
                    if voice.channel and voice.channel.id != target_channel.id:
                        await voice.move_to(target_channel)
                    return voice
                await self._cleanup_stale_voice(guild)
            elif guild.me and guild.me.voice:
                # Bot has a ghost Gateway voice state without a local VoiceClient (common after restart)
                await self._cleanup_stale_voice(guild)

            self._intentional_disconnects.discard(guild.id)
            last_failure: Optional[VoiceConnectionFailure] = None

            for attempt in range(1, max_attempts + 1):
                telemetry.channel_id = target_channel.id
                telemetry.channel_name = target_channel.name
                try:
                    vc = await target_channel.connect(timeout=timeout, reconnect=True, self_deaf=True, cls=DiagnosticVoiceClient)
                    if vc and vc.is_connected():
                        telemetry.stage = "connected"
                        telemetry.last_error = ""
                        return vc
                    raise VoiceConnectionFailure("VoiceClient returned disconnected state.", permanent=False, stage=telemetry.stage)
                except Exception as exc:
                    failure = classify_voice_error(exc, stage=telemetry.stage)
                    last_failure = failure
                    telemetry.record_error(str(failure), stage=failure.stage, close_code=failure.close_code)
                    voice_logger.warning("Voice connect attempt %d/%d failed guild=%s stage=%s: %s", attempt, max_attempts, guild.id, failure.stage, failure)
                    await self._cleanup_stale_voice(guild)
                    if failure.permanent or attempt >= max_attempts:
                        break
                    await asyncio.sleep(min(8.0, 1.2 * attempt + random.uniform(0.1, 0.5)))

            assert last_failure is not None
            raise last_failure

    async def disconnect_clean(self, guild: discord.Guild, *, force: bool = True) -> None:
        self.mark_intentional_disconnect(guild.id)
        voice = guild.voice_client
        if voice is not None:
            try:
                await asyncio.wait_for(voice.disconnect(force=force), timeout=6.0)
            except Exception:
                try:
                    voice.cleanup()
                except Exception:
                    pass
        self.get_telemetry(guild.id).stage = "disconnected"

    async def _was_kicked_by_moderator(self, guild: discord.Guild) -> bool:
        if not guild.me or not guild.me.guild_permissions.view_audit_log or not self.bot.user:
            return False
        try:
            now_ts = time.time()
            async for entry in guild.audit_logs(limit=3, action=discord.AuditLogAction.member_disconnect):
                if (now_ts - entry.created_at.timestamp()) <= 8.0:
                    target = getattr(entry, "target", None)
                    if target is None or target.id == self.bot.user.id:
                        return True
        except Exception:
            pass
        return False

    def schedule_recovery(
        self,
        guild: discord.Guild,
        channel_id: int,
        *,
        on_reconnected: Callable[[discord.VoiceClient], Awaitable[None]],
        on_give_up: Callable[[str], Awaitable[None]],
        check_should_recover: Callable[[], bool],
        max_attempts: int = 4,
    ) -> None:
        existing = self._recovery_tasks.get(guild.id)
        if existing and not existing.done():
            return

        async def _recover():
            try:
                await asyncio.sleep(2.0)
                if not check_should_recover():
                    return
                if await self._was_kicked_by_moderator(guild):
                    await on_give_up("Disconnected from voice by a server moderator.")
                    return
                existing_vc = guild.voice_client
                if existing_vc and existing_vc.is_connected():
                    await on_reconnected(existing_vc)
                    return

                for attempt in range(1, max_attempts + 1):
                    if not check_should_recover():
                        return
                    channel = guild.get_channel(channel_id)
                    if not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
                        await on_give_up("Voice channel no longer exists.")
                        return
                    try:
                        vc = await self.ensure_connected(guild, channel, timeout=30.0, max_attempts=1)
                        await on_reconnected(vc)
                        return
                    except VoiceConnectionFailure as err:
                        if err.permanent or attempt >= max_attempts:
                            await on_give_up(str(err))
                            return
                        await asyncio.sleep(min(15.0, (2.0 * (2 ** (attempt - 1))) + random.uniform(0.1, 0.6)))
            except asyncio.CancelledError:
                pass
            finally:
                self._recovery_tasks.pop(guild.id, None)

        self._recovery_tasks[guild.id] = asyncio.create_task(_recover(), name=f"voice-recovery-{guild.id}")


# ==============================================================================
# 5. MEDIA TOOLS: FFMPEG, OPUS, COOKIES & JS-RUNTIME AUTO-DISCOVERY
# ==============================================================================
ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")

AUDIO_FILTERS: Dict[str, str] = {
    "none": "",
    "bassboost": "bass=g=10:f=110:w=0.6",
    "treble": "treble=g=8",
    "nightcore": "asetrate=48000*1.25,aresample=48000,atempo=1.0",
    "slow": "asetrate=48000*0.85,aresample=48000,atempo=1.0",
    "vaporwave": "asetrate=48000*0.8,aresample=48000,atempo=1.0",
    "8d": "apulsator=hz=0.125",
    "karaoke": "stereotools=mlev=0.03",
    "echo": "aecho=0.8:0.88:60:0.4",
    "tremolo": "tremolo=f=5:d=0.7",
    "vibrato": "vibrato=f=6:d=0.5",
    "soft": "lowpass=f=5000",
}

ALLOWED_HOSTS = (
    "youtube.com",
    "youtu.be",
    "music.youtube.com",
    "soundcloud.com",
    "spotify.com",
    "open.spotify.com",
    "spotify.link",
    "spoti.fi",
)

_CACHED_FFMPEG: Optional[str] = None


def find_ffmpeg() -> Optional[str]:
    global _CACHED_FFMPEG
    if _CACHED_FFMPEG and os.path.isfile(_CACHED_FFMPEG):
        return _CACHED_FFMPEG

    def _is_usable(path: Path) -> bool:
        return path.is_file() and os.access(str(path), os.X_OK if os.name != "nt" else os.F_OK)

    env_ff = _clean_env_val(os.getenv("FFMPEG_PATH", ""))
    if env_ff:
        candidate = Path(env_ff).expanduser()
        if candidate.is_dir():
            candidate = candidate / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
        if _is_usable(candidate):
            _CACHED_FFMPEG = str(candidate)
            return _CACHED_FFMPEG

    for local_ff in (
        BASE_DIR / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg"),
        BASE_DIR / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg"),
    ):
        if _is_usable(local_ff):
            _CACHED_FFMPEG = str(local_ff)
            return _CACHED_FFMPEG

    found = shutil.which("ffmpeg")
    if found:
        _CACHED_FFMPEG = found
        return found

    if os.name != "nt":
        for p in (
            Path("/usr/bin/ffmpeg"),
            Path("/usr/local/bin/ffmpeg"),
            Path("/bin/ffmpeg"),
            Path("/home/container/.local/bin/ffmpeg"),
            Path.home() / ".local" / "bin" / "ffmpeg",
            Path.home() / "bin" / "ffmpeg",
        ):
            if _is_usable(p):
                _CACHED_FFMPEG = str(p)
                return _CACHED_FFMPEG
    else:
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            patterns = [
                os.path.join(local_app, "Microsoft", "WinGet", "Packages", "*FFmpeg*", "**", "ffmpeg.exe"),
                os.path.join(local_app, "Microsoft", "WinGet", "Links", "ffmpeg.exe"),
                os.path.join(local_app, "Programs", "ffmpeg", "**", "ffmpeg.exe"),
            ]
            for pat in patterns:
                matches = sorted(glob.glob(pat, recursive=True))
                if matches and os.path.isfile(matches[0]):
                    _CACHED_FFMPEG = matches[0]
                    return _CACHED_FFMPEG
        for cand in (
            Path("C:/ffmpeg/bin/ffmpeg.exe"),
            Path("C:/Program Files/ffmpeg/bin/ffmpeg.exe"),
        ):
            if cand.is_file():
                _CACHED_FFMPEG = str(cand)
                return _CACHED_FFMPEG

    try:
        import imageio_ffmpeg  # type: ignore
        bundled = imageio_ffmpeg.get_ffmpeg_exe()
        if bundled and os.path.isfile(bundled):
            _CACHED_FFMPEG = bundled
            return _CACHED_FFMPEG
    except Exception:
        pass

    return None


def ensure_opus_loaded() -> bool:
    if discord.opus.is_loaded():
        return True
    try:
        if discord.opus._load_default():
            return True
    except Exception:
        pass
    if os.name != "nt":
        candidates = []
        found = ctypes.util.find_library("opus")
        if found:
            candidates.append(found)
        candidates.extend([
            "libopus.so.0",
            "libopus.so",
            "opus",
            "/usr/lib/x86_64-linux-gnu/libopus.so.0",
            "/usr/lib/aarch64-linux-gnu/libopus.so.0",
            "/usr/lib/libopus.so.0",
            "/usr/local/lib/libopus.so.0",
            "/lib/x86_64-linux-gnu/libopus.so.0",
        ])
        for candidate in candidates:
            try:
                discord.opus.load_opus(candidate)
                if discord.opus.is_loaded():
                    return True
            except Exception:
                continue
    return discord.opus.is_loaded()


def _is_valid_netscape_cookies(path: Path) -> bool:
    if not path.is_file() or not os.access(str(path), os.R_OK):
        return False
    try:
        valid_rows = 0
        expired_rows = 0
        now_epoch = int(time.time())
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for idx, line in enumerate(f):
                if idx > 5000:
                    break
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                parts = line.rstrip("\r\n").split("\t")
                if len(parts) >= 7:
                    valid_rows += 1
                    try:
                        exp = int(parts[4])
                        if 0 < exp < now_epoch:
                            expired_rows += 1
                    except ValueError:
                        pass
        return valid_rows > 0 and expired_rows < valid_rows
    except OSError:
        return False


def discover_effective_cookies_path() -> Optional[str]:
    explicit = _clean_env_val(os.getenv("YTDLP_COOKIES_PATH", "")) or _clean_env_val(os.getenv("YOUTUBE_COOKIES_PATH", ""))
    if explicit:
        p = Path(explicit).expanduser()
        if not p.is_absolute() and (BASE_DIR / p).is_file():
            p = BASE_DIR / p
        return str(p) if _is_valid_netscape_cookies(p) else None

    for cand in (
        BASE_DIR / "cookies.txt",
        BASE_DIR / "youtube_cookies.txt",
        BASE_DIR / "cookies" / "cookies.txt",
        BASE_DIR / "cookies" / "youtube.txt",
        Path.home() / "cookies.txt",
    ):
        if _is_valid_netscape_cookies(cand):
            return str(cand)
    return None


def discover_js_runtimes() -> Dict[str, Dict[str, str]]:
    runtimes: Dict[str, Dict[str, str]] = {}
    search_map: List[Tuple[str, List[str], List[Path]]] = [
        ("deno", ["deno"], [Path.home() / ".deno" / "bin" / ("deno.exe" if os.name == "nt" else "deno"), Path("/usr/local/bin/deno"), Path("/usr/bin/deno")]),
        ("node", ["node", "nodejs"], [Path("/usr/bin/node"), Path("/usr/local/bin/node")]),
        ("bun", ["bun"], [Path.home() / ".bun" / "bin" / ("bun.exe" if os.name == "nt" else "bun"), Path("/usr/local/bin/bun")]),
        ("quickjs", ["qjs", "quickjs"], [Path("/usr/local/bin/qjs"), Path("/usr/bin/qjs")]),
    ]
    for rt_name, bins, extra_paths in search_map:
        found: Optional[str] = None
        for b in bins:
            w = shutil.which(b)
            if w and os.path.isfile(w):
                found = w
                break
        if not found:
            for p in extra_paths:
                if p.is_file():
                    found = str(p)
                    break
        if found:
            runtimes[rt_name] = {"path": found}
    return runtimes


# ==============================================================================
# 6. UI HELPERS, FAVORITES & TRACK EXTRACTION ENGINE
# ==============================================================================
def format_clock(seconds: Optional[int]) -> str:
    if not seconds or seconds < 0:
        return "00:00"
    s = int(seconds)
    h, remainder = divmod(s, 3600)
    m, sec = divmod(remainder, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h > 0 else f"{m:02d}:{sec:02d}"


def progress_bar(elapsed: int, total: int, length: int = 14) -> str:
    if total <= 0:
        return "━" * length
    fraction = min(1.0, max(0.0, elapsed / total))
    filled = min(length, round(fraction * length))
    return "━" * filled + "🔘" + "─" * (length - filled)


_ANIM_DISC_FRAMES: Tuple[str, ...] = ("💿", "📀", "🎵", "🎶")
_ANIM_EQ_FRAMES: Tuple[str, ...] = ("▁▃▅▇", "▃▅▇▅", "▅▇▅▃", "▇▅▃▁", "▅▃▁▃", "▃▁▃▅")
_ANIM_WIDE_EQ_FRAMES: Tuple[str, ...] = (
    "▁▂▄▆█▆▄▂▁▃▆",
    "▂▄▆█▆▄▂▁▃▆█",
    "▄▆█▆▄▂▁▃▆█▆",
    "▆█▆▄▂▁▃▆█▆▄",
    "█▆▄▂▁▃▆█▆▄▂",
    "▆▄▂▁▃▆█▆▄▂▁",
)
_ANIM_SPARK_FRAMES: Tuple[str, ...] = ("✨", "⚡", "💫", "🎶")


def _load_favorites() -> Dict[str, List[Dict[str, Any]]]:
    if FAV_FILE.is_file():
        try:
            data = json.loads(FAV_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return {}


def _save_favorites(data: Dict[str, List[Dict[str, Any]]]) -> None:
    try:
        FAV_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError as exc:
        logger.debug("Failed saving favorites: %s", exc)


FAVORITES: Dict[str, List[Dict[str, Any]]] = _load_favorites()


def make_embed(title: Optional[str] = None, description: Optional[str] = None, color: discord.Color = discord.Color.blurple()) -> discord.Embed:
    embed = discord.Embed(title=title, description=str(description)[:4096] if description else None, color=color)
    if FOOTER_TEXT:
        embed.set_footer(text=FOOTER_TEXT)
    return embed


def success_embed(text: str) -> discord.Embed:
    return make_embed(description=f"✅ {text}", color=discord.Color.green())


def error_embed(text: str) -> discord.Embed:
    return make_embed(description=f"❌ {text}", color=discord.Color.red())


def info_embed(text: str) -> discord.Embed:
    return make_embed(description=f"ℹ️ {text}", color=discord.Color.blurple())


async def safe_respond(interaction: discord.Interaction, *, embed: Optional[discord.Embed] = None, view: Optional[discord.ui.View] = None, ephemeral: bool = False):
    try:
        kwargs: Dict[str, Any] = {"allowed_mentions": discord.AllowedMentions.none()}
        if embed is not None:
            kwargs["embed"] = embed
        if view is not None:
            kwargs["view"] = view
        if interaction.response.is_done():
            await interaction.followup.send(**kwargs, ephemeral=ephemeral)
        else:
            await interaction.response.send_message(**kwargs, ephemeral=ephemeral)
    except (discord.NotFound, discord.HTTPException) as exc:
        logger.debug("Interaction response skipped: %s", exc)


class Track:
    def __init__(
        self,
        title: str,
        query: str,
        requester: str,
        url: str = "",
        duration: int = 0,
        author: str = "",
        thumbnail: str = "",
        webpage_url: str = "",
        source_provider: str = "youtube",
        fallback_attempted: bool = False,
        is_fallback: bool = False,
        http_headers: Optional[Dict[str, str]] = None,
        protocol: str = "https",
        stream_resolved_at: float = 0.0,
    ):
        self.title = title
        self.query = query
        self.requester = requester
        self.url = url
        self.duration = duration
        self.author = author
        self.thumbnail = thumbnail
        self.webpage_url = webpage_url or (query if query.startswith("http") else "")
        self.source_provider = source_provider
        self.fallback_attempted = fallback_attempted
        self.is_fallback = is_fallback
        self.http_headers: Dict[str, str] = dict(http_headers or {})
        self.protocol = (protocol or "https").lower()
        self.stream_resolved_at = stream_resolved_at


class ExtractionError(Exception):
    def __init__(self, message: str, permanent: bool = False, category: str = "generic"):
        super().__init__(message)
        self.permanent = permanent
        self.category = category


def _build_ydl_opts(
    extra_opts: Optional[Dict[str, Any]] = None,
    *,
    include_cookies: bool = True,
    player_clients: Optional[List[str]] = None,
    enable_js: bool = False,
) -> Dict[str, Any]:
    opts: Dict[str, Any] = {
        "format": "bestaudio[ext=webm]/bestaudio[ext=m4a]/bestaudio*/best",
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "default_search": "ytsearch",
        "socket_timeout": min(12, YTDLP_SOCKET_TIMEOUT),
        "retries": 1,
        "extractor_retries": 1,
        "restrictfilenames": True,
        "nocheckcertificate": False,
        "buffersize": 1024 * 32,
        "http_chunk_size": 1048576,
    }
    if YTDLP_FORCE_IPV4:
        opts["source_address"] = "0.0.0.0"

    if enable_js:
        js_rts = discover_js_runtimes()
        if js_rts:
            opts["js_runtimes"] = js_rts
        if YTDLP_REMOTE_EJS:
            opts["remote_components"] = ["ejs:github"]

    if include_cookies:
        cookies_file = discover_effective_cookies_path()
        if cookies_file:
            opts["cookiefile"] = cookies_file

    if player_clients:
        opts["extractor_args"] = {"youtube": {"player_client": player_clients}}

    if extra_opts:
        opts.update(extra_opts)
    return opts


def classify_ytdlp_error(exc: Exception) -> ExtractionError:
    raw = ANSI_ESCAPE_RE.sub("", str(exc)).strip()
    lower = raw.lower()

    if "cookies are no longer valid" in lower or ("cookie" in lower and ("expired" in lower or "invalid" in lower)):
        return ExtractionError("YouTube cookies expired or invalid. Place fresh `cookies.txt` next to `bot.py` or rely on SoundCloud fallback.", permanent=True, category="cookies_invalid")
    if "sign in to confirm your age" in lower or "age-restricted" in lower or "inappropriate for some users" in lower:
        return ExtractionError("This video is age-restricted and requires `cookies.txt` to access.", permanent=True, category="age_restricted")
    if "confirm you're not a bot" in lower or "confirm you’re not a bot" in lower or "sign in to confirm" in lower:
        return ExtractionError("YouTube requested verification. Place `cookies.txt` next to `bot.py` or try searching by song name.", permanent=True, category="youtube_verification")
    if "unable to extract" in lower and ("js" in lower or "player" in lower or "nsig" in lower or "signature" in lower):
        return ExtractionError("yt-dlp failed parsing YouTube signatures; update yt-dlp.", permanent=False, category="outdated_ytdlp")
    if "private video" in lower or "members-only" in lower or "join this channel" in lower:
        return ExtractionError("This video is private or members-only.", permanent=True, category="private")
    if "not available in your country" in lower or "geo-restricted" in lower or "uploader has not made this video available" in lower:
        return ExtractionError("This video is region-restricted.", permanent=True, category="geo_restricted")
    if "video unavailable" in lower or "this video has been removed" in lower or "account associated with this video has been terminated" in lower:
        return ExtractionError("This video is unavailable or has been removed.", permanent=True, category="unavailable")
    if "drm" in lower:
        return ExtractionError("This media source uses DRM protection.", permanent=True, category="drm")
    if "timed out" in lower or "timeout" in lower or "temporary failure in name resolution" in lower:
        return ExtractionError("Connection to the audio provider timed out.", permanent=False, category="timeout")
    if "http error 403" in lower or "403: forbidden" in lower:
        return ExtractionError("Provider denied access (HTTP 403). Trying alternative source.", permanent=False, category="http_403")

    clean = raw.splitlines()[-1] if raw else "Failed to extract audio."
    if clean.lower().startswith("error:"):
        clean = clean[6:].strip()
    return ExtractionError(clean[:220] or "Failed to extract audio.", permanent=False, category="generic")


def validate_query_input(query: str):
    query = query.strip()
    if not query:
        raise ExtractionError("Please enter a song name or supported URL.", permanent=True)
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", query):
        parsed = urlparse(query)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ExtractionError("Please provide a valid HTTP/HTTPS link or search query.", permanent=True)
        host = parsed.hostname.lower()
        if not any(host == h or host.endswith("." + h) for h in ALLOWED_HOSTS):
            raise ExtractionError("Unsupported link host. Supported: YouTube, SoundCloud, Spotify.", permanent=True)


def _is_youtube_target(query: str) -> bool:
    q = (query or "").strip()
    if q.startswith(("ytsearch", "ytmsearch")):
        return True
    if q.startswith(("http://", "https://")):
        host = (urlparse(q).hostname or "").lower()
        return any(h in host for h in ("youtube.com", "youtu.be", "youtube-nocookie.com"))
    return not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", q)


async def async_extract_info(query: str, extra_opts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    loop = asyncio.get_running_loop()

    def _run_once(ydl_opts: Dict[str, Any]) -> Dict[str, Any]:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            data = ydl.extract_info(query, download=False)
        if not data:
            raise ExtractionError("No playable audio streams found for that query.", permanent=True)
        return data

    primary_opts = _build_ydl_opts(extra_opts)
    try:
        return await loop.run_in_executor(None, lambda: _run_once(primary_opts))
    except yt_dlp.utils.DownloadError as dl_err:
        primary_err = classify_ytdlp_error(dl_err)
    except ExtractionError as ext_err:
        primary_err = ext_err

    allow_client_retry = (
        _is_youtube_target(query)
        and (not extra_opts or "extractor_args" not in extra_opts)
        and primary_err.category in ("youtube_verification", "cookies_invalid", "http_403", "outdated_ytdlp", "generic")
    )

    if allow_client_retry:
        has_cookies = bool(primary_opts.get("cookiefile"))
        retry_profiles: List[Tuple[Optional[List[str]], bool, bool]] = []
        if primary_err.category == "cookies_invalid":
            retry_profiles.append((["android_vr"], False, False))
            retry_profiles.append((["mweb", "web_safari"], False, True))
        elif primary_err.category == "outdated_ytdlp":
            retry_profiles.append((None, has_cookies, True))
            retry_profiles.append((["android_vr"], False, False))
        else:
            retry_profiles.append((["android_vr"], False if has_cookies else True, False))
            retry_profiles.append((["mweb", "web_safari"], has_cookies, True))
            retry_profiles.append((["ios", "tv_downgraded"], False, False))

        fast_extra = dict(extra_opts or {})
        fast_extra.setdefault("socket_timeout", 10)
        fast_extra.setdefault("retries", 0)
        fast_extra.setdefault("extractor_retries", 0)
        if "format" not in fast_extra and "requested format" in str(primary_err).lower():
            fast_extra["format"] = "bestaudio/best*/best"

        for clients, use_cookies, use_js in retry_profiles:
            retry_opts = _build_ydl_opts(fast_extra, include_cookies=use_cookies, player_clients=clients, enable_js=use_js)
            try:
                return await loop.run_in_executor(None, lambda o=retry_opts: _run_once(o))
            except (yt_dlp.utils.DownloadError, ExtractionError):
                pass

    if primary_err.category == "cookies_invalid":
        raise ExtractionError(str(primary_err), permanent=True, category="youtube_verification")
    raise primary_err


async def resolve_track_stream(track: Track, *, force_refresh: bool = False) -> Tuple[str, Dict[str, str], str]:
    if not force_refresh and track.url and track.stream_resolved_at > 0 and (time.monotonic() - track.stream_resolved_at) < 180.0:
        return track.url, track.http_headers, track.protocol

    query = track.query if track.source_provider == "spotify" else (track.webpage_url or track.query)
    info = await async_extract_info(query)

    if "entries" in info:
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise ExtractionError(f"Could not match '{track.title}' to a playable audio source.", permanent=True)
        info = entries[0]

    stream_url = info.get("url")
    if not stream_url:
        raise ExtractionError("Failed to obtain a direct audio stream URL.", permanent=False)

    track.url = stream_url
    if not track.duration:
        track.duration = int(info.get("duration") or 0)
    if not track.author:
        track.author = info.get("artist") or info.get("uploader") or info.get("channel") or ""
    if not track.thumbnail:
        track.thumbnail = info.get("thumbnail") or ""
    if not track.webpage_url:
        track.webpage_url = info.get("webpage_url") or query

    headers = info.get("http_headers") or {}
    protocol = (info.get("protocol") or "https").lower()
    track.http_headers = dict(headers)
    track.protocol = protocol
    track.stream_resolved_at = time.monotonic()
    return stream_url, headers, protocol


# ==============================================================================
# 7. SPOTIFY RESOLVER + SMART SOUNDCLOUD FALLBACK
# ==============================================================================
class SpotifyResolver:
    def __init__(self):
        self._session: Optional[aiohttp.ClientSession] = None
        self._token: Optional[str] = None
        self._expires_at: float = 0.0
        self._token_lock = asyncio.Lock()
        self.last_auth_error: Optional[str] = None

    async def get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        return self._session

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    async def _fetch_token(self, force_refresh: bool = False) -> Optional[str]:
        if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET:
            return None
        async with self._token_lock:
            now = time.monotonic()
            if not force_refresh and self._token and now < self._expires_at:
                return self._token
            session = await self.get_session()
            creds = base64.b64encode(f"{SPOTIFY_CLIENT_ID}:{SPOTIFY_CLIENT_SECRET}".encode("utf-8")).decode("ascii")
            try:
                async with session.post(
                    "https://accounts.spotify.com/api/token",
                    data={"grant_type": "client_credentials"},
                    headers={"Authorization": f"Basic {creds}"},
                ) as resp:
                    if resp.status != 200:
                        self._token = None
                        self._expires_at = 0.0
                        self.last_auth_error = f"Spotify auth rejected (HTTP {resp.status})."
                        return None
                    payload = await resp.json()
                    token = payload.get("access_token")
                    if not token:
                        return None
                    self._token = token
                    self._expires_at = now + max(60, int(payload.get("expires_in") or 3600) - 60)
                    self.last_auth_error = None
                    return self._token
            except aiohttp.ClientError as exc:
                self.last_auth_error = f"Spotify network error: {type(exc).__name__}"
                return None

    async def _api_get(self, url: str) -> Tuple[int, Optional[Dict[str, Any]]]:
        token = await self._fetch_token()
        if not token:
            return 401, None
        session = await self.get_session()
        async with session.get(url, headers={"Authorization": f"Bearer {token}"}) as resp:
            if resp.status == 401:
                token = await self._fetch_token(force_refresh=True)
                if not token:
                    return 401, None
                async with session.get(url, headers={"Authorization": f"Bearer {token}"}) as retry_resp:
                    return retry_resp.status, (await retry_resp.json() if retry_resp.status == 200 else None)
            return resp.status, (await resp.json() if resp.status == 200 else None)

    async def _expand_shortlink(self, url: str) -> str:
        host = (urlparse(url).hostname or "").lower()
        if host not in ("spotify.link", "spoti.fi"):
            return url
        session = await self.get_session()
        try:
            async with session.get(url, allow_redirects=True) as resp:
                final_url = str(resp.url)
                if "spotify.com" in (urlparse(final_url).hostname or "").lower():
                    return final_url
        except Exception:
            pass
        return url

    @staticmethod
    def _parse_spotify_target(url: str) -> Tuple[str, str]:
        if url.startswith("spotify:"):
            parts = url.split(":")
            if len(parts) >= 3 and parts[1] in ("track", "album", "playlist"):
                return parts[1], parts[2]
        match = re.search(r"/(track|album|playlist)/([A-Za-z0-9]+)", urlparse(url).path)
        if not match:
            raise ExtractionError("Invalid Spotify URL.", permanent=True)
        return match.groups()

    @staticmethod
    def _clean_text(text: str) -> str:
        return (text or "").replace("\xa0", " ").strip()

    async def resolve(self, url: str, requester: str) -> List[Track]:
        url = await self._expand_shortlink(url)
        kind, item_id = self._parse_spotify_target(url)

        if SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET:
            status, data = await self._api_get(f"https://api.spotify.com/v1/{kind}s/{item_id}")
            if status == 200 and data:
                if kind == "track":
                    artists = ", ".join(a["name"] for a in data.get("artists", []) if a.get("name"))
                    title = self._clean_text(data.get("name") or "Unknown Track")
                    imgs = (data.get("album") or {}).get("images") or []
                    thumb = imgs[0].get("url", "") if imgs else ""
                    dur = int((data.get("duration_ms") or 0) / 1000)
                    web_url = (data.get("external_urls") or {}).get("spotify", url)
                    return [Track(title=title, query=f"ytsearch1:{title} - {artists}" if artists else f"ytsearch1:{title}", requester=requester, author=artists, duration=dur, thumbnail=thumb, webpage_url=web_url, source_provider="spotify")]

                album_images = data.get("images") or []
                page = data.get("tracks") or {}
                items = list(page.get("items") or [])
                while page.get("next") and len(items) < MAX_QUEUE:
                    next_url = page["next"]
                    if urlparse(next_url).hostname != "api.spotify.com":
                        break
                    n_status, n_data = await self._api_get(next_url)
                    if n_status != 200 or not n_data:
                        break
                    page = n_data
                    items.extend(page.get("items") or [])

                tracks: List[Track] = []
                for entry in items[:MAX_QUEUE]:
                    t = entry.get("track", entry) if entry else None
                    if not t or not t.get("name"):
                        continue
                    artists = ", ".join(a["name"] for a in t.get("artists", []) if a.get("name"))
                    title = self._clean_text(t.get("name"))
                    t_imgs = (t.get("album") or {}).get("images") or album_images
                    thumb = t_imgs[0].get("url", "") if t_imgs else ""
                    dur = int((t.get("duration_ms") or 0) / 1000)
                    web_url = (t.get("external_urls") or {}).get("spotify", url)
                    tracks.append(Track(title=title, query=f"ytsearch1:{title} - {artists}" if artists else f"ytsearch1:{title}", requester=requester, author=artists, duration=dur, thumbnail=thumb, webpage_url=web_url, source_provider="spotify"))
                if tracks:
                    return tracks

        try:
            session = await self.get_session()
            async with session.get(f"https://open.spotify.com/embed/{kind}/{item_id}", headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"}) as resp:
                if resp.status == 200:
                    html_txt = await resp.text()
                    match = re.search(r"<script[^>]*id=[\"']__NEXT_DATA__[\"'][^>]*>(.*?)</script>", html_txt) or re.search(r"__NEXT_DATA__.*?>(.*?)</script>", html_txt)
                    if match:
                        entity = json.loads(match.group(1)).get("props", {}).get("pageProps", {}).get("state", {}).get("data", {}).get("entity", {})
                        visual = (entity.get("visualIdentity") or {}).get("image") or []
                        cover_thumb = visual[-1].get("url", "") if visual else ""
                        if kind == "track" and entity.get("name"):
                            title = self._clean_text(entity.get("name"))
                            artists = self._clean_text(", ".join(a.get("name", "") for a in entity.get("artists", []) if a.get("name")))
                            dur = int((entity.get("duration") or 0) / 1000)
                            return [Track(title=title, query=f"ytsearch1:{title} - {artists}" if artists else f"ytsearch1:{title}", requester=requester, author=artists, duration=dur, thumbnail=cover_thumb, webpage_url=url, source_provider="spotify")]
                        tracks = []
                        for item in (entity.get("trackList") or [])[:MAX_QUEUE]:
                            title = self._clean_text(item.get("title", ""))
                            artists = self._clean_text(item.get("subtitle", ""))
                            dur = int((item.get("duration") or 0) / 1000)
                            if title:
                                tracks.append(Track(title=title, query=f"ytsearch1:{title} - {artists}" if artists else f"ytsearch1:{title}", requester=requester, author=artists, duration=dur, thumbnail=cover_thumb, webpage_url=url, source_provider="spotify"))
                        if tracks:
                            return tracks
        except Exception as exc:
            logger.debug("Spotify embed fallback failed: %s", exc)

        if kind == "track":
            try:
                session = await self.get_session()
                async with session.get(f"https://open.spotify.com/oembed?url={quote(url)}") as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        title = self._clean_text(data.get("title", ""))
                        if title:
                            return [Track(title=title, query=f"ytsearch1:{title}", requester=requester, thumbnail=data.get("thumbnail_url", ""), webpage_url=url, source_provider="spotify")]
            except Exception:
                pass

        raise ExtractionError(f"Could not resolve this Spotify {kind}. Make sure it is public.", permanent=True)


spotify_resolver = SpotifyResolver()


def _normalize_youtube_watch_url(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    vid = ""
    if "youtu.be" in host:
        vid = parsed.path.strip("/").split("/")[0]
    elif "youtube.com" in host:
        vid = (parse_qs(parsed.query).get("v") or [""])[0]
        if not vid:
            m = re.search(r"/(?:shorts|embed|live)/([A-Za-z0-9_-]{11})", parsed.path)
            if m:
                vid = m.group(1)
    return f"https://www.youtube.com/watch?v={vid}" if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid or "") else url


async def _fetch_youtube_oembed_metadata(url: str) -> Tuple[str, str]:
    norm_url = _normalize_youtube_watch_url(url)
    session = await spotify_resolver.get_session()
    for endpoint in (
        f"https://www.youtube.com/oembed?url={quote(norm_url, safe='')}&format=json",
        f"https://noembed.com/embed?url={quote(norm_url, safe='')}",
    ):
        try:
            async with session.get(endpoint, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                if resp.status == 200:
                    data = await resp.json(content_type=None)
                    title = (data.get("title") or "").strip()
                    author = (data.get("author_name") or "").strip()
                    if title and title.lower() not in ("youtube", "youtube music"):
                        return title, author
        except Exception:
            pass
    try:
        async with session.get(norm_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=aiohttp.ClientTimeout(total=8)) as resp:
            if resp.status == 200:
                body = await resp.text(errors="replace")
                m = re.search(r"<title>(.*?)</title>", body, re.IGNORECASE | re.DOTALL)
                if m:
                    cleaned = re.sub(r"\s*-\s*YouTube(?:\s+Music)?$", "", html.unescape(m.group(1)).strip(), flags=re.IGNORECASE).strip()
                    if cleaned and cleaned.lower() not in ("youtube", "youtube music", "before you continue to youtube"):
                        return cleaned, ""
    except Exception:
        pass
    return "", ""


async def search_alternative_tracks(search_term: str, requester: str, limit: int = 5, *, include_youtube: bool = True) -> List[Track]:
    clean_term = re.sub(r"\s+", " ", (search_term or "").strip())[:180]
    if not clean_term:
        return []

    candidates: List[Track] = []
    preview_fallbacks: List[Track] = []
    seen_urls: set[str] = set()
    prefixes = [f"scsearch{max(limit, 8)}:{clean_term}"]
    if include_youtube:
        prefixes.append(f"ytsearch{limit}:{clean_term}")

    for search_q in prefixes:
        provider = "soundcloud" if search_q.startswith("scsearch") else "youtube"
        try:
            info = await async_extract_info(search_q, extra_opts={"extract_flat": True, "noplaylist": False})
            for item in (info.get("entries") or [])[:max(limit, 8)]:
                if not item:
                    continue
                t_title = (item.get("title") or "").strip()
                if not t_title or t_title in ("[Private video]", "[Deleted video]"):
                    continue
                w_url = item.get("webpage_url") or item.get("url") or ""
                if not w_url and provider == "youtube":
                    vid = item.get("id") or ""
                    if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                        w_url = f"https://www.youtube.com/watch?v={vid}"
                if not w_url or w_url in seen_urls:
                    continue
                seen_urls.add(w_url)
                dur = int(item.get("duration") or 0)
                stream_hint = str(item.get("url") or "").lower()
                is_sc_preview = provider == "soundcloud" and ("/preview/" in stream_hint or dur == 30)
                trk = Track(
                    title=t_title,
                    query=w_url,
                    requester=requester,
                    duration=dur,
                    author=item.get("artist") or item.get("uploader") or item.get("channel") or "",
                    thumbnail=item.get("thumbnail") or "",
                    webpage_url=w_url,
                    source_provider=provider,
                    fallback_attempted=True,
                    is_fallback=True,
                )
                if is_sc_preview:
                    preview_fallbacks.append(trk)
                else:
                    candidates.append(trk)
        except Exception:
            pass
        if len(candidates) >= limit:
            break

    if len(candidates) < limit and preview_fallbacks:
        candidates.extend(preview_fallbacks)
    return candidates[:limit]


async def resolve_track_fallback(track: Track, *, include_youtube: bool = False) -> Tuple[Optional[Track], List[Track], str]:
    if not YTDLP_SEARCH_FALLBACK or track.fallback_attempted:
        return None, [], ""

    title = track.title
    author = track.author
    if (not title or title.startswith("http")) and track.webpage_url:
        o_title, o_author = await _fetch_youtube_oembed_metadata(track.webpage_url)
        if o_title:
            title = o_title
            author = author or o_author
    if not title or title.startswith("http"):
        return None, [], ""

    search_term = f"{title} {author}".strip() if author and author.lower() not in title.lower() else title
    candidates = await search_alternative_tracks(search_term, track.requester, limit=5, include_youtube=include_youtube)
    if not candidates and not include_youtube and track.source_provider == "spotify":
        candidates = await search_alternative_tracks(search_term, track.requester, limit=5, include_youtube=True)
    if not candidates:
        return None, [], ""

    chosen = candidates[0]
    notice = f"🔄 YouTube could not play directly — switched to **{chosen.source_provider.title()}** match for **{discord.utils.escape_markdown(title)[:90]}**."
    return chosen, candidates, notice


class AlternativeTrackSelect(discord.ui.Select):
    def __init__(self, bot_ref: commands.Bot, candidates: List[Track]):
        self.bot_ref = bot_ref
        self.candidates = candidates[:5]
        options = [
            discord.SelectOption(
                label=f"{i + 1}. {t.title[:78]}",
                value=str(i),
                description=f"{t.source_provider.title()} • {t.author[:40] or 'Unknown'} • {format_clock(t.duration)}"[:95],
            )
            for i, t in enumerate(self.candidates)
        ]
        super().__init__(placeholder="🔀 Pick a different match for this song...", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction):
        try:
            voice, player = await require_same_voice(interaction)
        except ExtractionError as err:
            await safe_respond(interaction, embed=error_embed(str(err)), ephemeral=True)
            return
        chosen = self.candidates[int(self.values[0])]
        player.queue.appendleft(chosen)
        if voice and (voice.is_playing() or voice.is_paused()):
            player._interrupt_reason = "skip"
            voice.stop()
        else:
            player.start()
        await safe_respond(interaction, embed=success_embed(f"Switched to: **{discord.utils.escape_markdown(chosen.title)[:100]}** (`{chosen.source_provider.title()}`)"))


class AlternativeTrackSelectView(discord.ui.View):
    def __init__(self, bot_ref: commands.Bot, candidates: List[Track], requester_id: Optional[int] = None, timeout: float = 90.0):
        super().__init__(timeout=timeout)
        self.requester_id = requester_id
        self.add_item(AlternativeTrackSelect(bot_ref, candidates))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.requester_id and interaction.user.id != self.requester_id:
            if not (isinstance(interaction.user, discord.Member) and interaction.user.guild_permissions.manage_guild):
                await safe_respond(interaction, embed=error_embed("Only the requester can switch alternative matches."), ephemeral=True)
                return False
        return True


async def extract_tracks_from_input(query: str, requester: str) -> List[Track]:
    query = query.strip()
    if query.startswith("spotify:"):
        return await spotify_resolver.resolve(query, requester)

    validate_query_input(query)
    parsed = urlparse(query)
    host = (parsed.hostname or "").lower()

    if "spotify.com" in host or host in ("spotify.link", "spoti.fi"):
        return await spotify_resolver.resolve(query, requester)

    qs = parse_qs(parsed.query)
    list_id = (qs.get("list") or [""])[0]
    video_id = (qs.get("v") or [""])[0]
    is_yt = ("youtube.com" in host or "youtu.be" in host)
    is_yt_playlist = is_yt and ("/playlist" in parsed.path or (bool(list_id) and (not video_id or not list_id.startswith("RD"))))

    if is_yt_playlist:
        data = await async_extract_info(query, extra_opts={"noplaylist": False, "extract_flat": True, "playlistend": MAX_QUEUE, "skip_download": True})
        entries = [e for e in (data.get("entries") or []) if e]
        if not entries:
            raise ExtractionError("YouTube playlist is empty, private, or unavailable.", permanent=True)

        tracks: List[Track] = []
        for item in entries:
            vid = item.get("id") or ""
            if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                continue
            title = item.get("title") or f"YouTube Video ({vid})"
            if title in ("[Private video]", "[Deleted video]"):
                continue
            v_url = f"https://www.youtube.com/watch?v={vid}"
            tracks.append(Track(
                title=title,
                query=v_url,
                requester=requester,
                duration=int(item.get("duration") or 0),
                author=item.get("artist") or item.get("uploader") or item.get("channel") or "",
                thumbnail=item.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                webpage_url=v_url,
                source_provider="youtube",
            ))
        if not tracks:
            raise ExtractionError("No public playable videos found in that playlist.", permanent=True)
        return tracks

    is_url = query.startswith(("http://", "https://"))
    search_query = query if is_url else f"ytsearch1:{query}"
    info = await async_extract_info(
        search_query,
        extra_opts={"noplaylist": False if "soundcloud.com" in host and "/sets/" in parsed.path else True},
    )

    if "entries" in info:
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise ExtractionError("No playable results found for your search.", permanent=True)
        if not is_url:
            info = entries[0]
        else:
            sc_tracks = []
            for item in entries[:MAX_QUEUE]:
                w_url = item.get("webpage_url") or item.get("url") or ""
                if not w_url:
                    continue
                sc_tracks.append(Track(
                    title=item.get("title") or "Unknown Track",
                    query=w_url,
                    requester=requester,
                    url=item.get("url", ""),
                    duration=int(item.get("duration") or 0),
                    author=item.get("artist") or item.get("uploader") or "",
                    thumbnail=item.get("thumbnail") or "",
                    webpage_url=w_url,
                    source_provider="soundcloud",
                ))
            if not sc_tracks:
                raise ExtractionError("No playable tracks found in SoundCloud set.", permanent=True)
            return sc_tracks

    stream_url = info.get("url", "")
    return [Track(
        title=info.get("title") or query,
        query=search_query,
        requester=requester,
        url=stream_url,
        duration=int(info.get("duration") or 0),
        author=info.get("artist") or info.get("uploader") or info.get("channel") or "",
        thumbnail=info.get("thumbnail") or "",
        webpage_url=info.get("webpage_url") or (query if is_url else ""),
        source_provider="soundcloud" if "soundcloud.com" in host else "youtube",
        http_headers=info.get("http_headers") or {},
        protocol=(info.get("protocol") or "https").lower(),
        stream_resolved_at=time.monotonic() if stream_url else 0.0,
    )]


async def extract_tracks_with_fallback(query: str, requester: str) -> Tuple[List[Track], str, List[Track]]:
    clean_q = query.strip()
    try:
        tracks = await extract_tracks_from_input(clean_q, requester)
        return tracks, "", []
    except ExtractionError as err:
        host = (urlparse(clean_q).hostname or "").lower()
        is_url = clean_q.startswith(("http://", "https://")) or clean_q.startswith("spotify:")
        is_yt_url = clean_q.startswith(("http://", "https://")) and ("youtube.com" in host or "youtu.be" in host)
        fallback_cats = ("youtube_verification", "cookies_invalid", "age_restricted", "http_403", "outdated_ytdlp", "unavailable", "generic")

        if YTDLP_SEARCH_FALLBACK and err.category in fallback_cats:
            if is_yt_url:
                seed = Track(title="", query=clean_q, requester=requester, webpage_url=clean_q, source_provider="youtube")
                chosen, candidates, notice = await resolve_track_fallback(seed, include_youtube=False)
                if chosen:
                    return [chosen], notice, candidates
            elif not is_url:
                candidates = await search_alternative_tracks(clean_q, requester, limit=5, include_youtube=False)
                if candidates:
                    chosen = candidates[0]
                    notice = f"🔄 YouTube requested verification — automatically playing **SoundCloud** match for **{discord.utils.escape_markdown(clean_q)[:90]}**."
                    return [chosen], notice, candidates
        raise


# ==============================================================================
# 8. PER-GUILD PLAYER & ANIMATED MUSIC PANEL
# ==============================================================================
class LoopMode:
    OFF = "off"
    TRACK = "track"
    QUEUE = "queue"


class GuildPlayer:
    def __init__(self, bot_ref: commands.Bot, guild: discord.Guild):
        self.bot = bot_ref
        self.guild = guild
        self.queue: deque[Track] = deque()
        self.history: deque[Track] = deque(maxlen=30)
        self.current: Optional[Track] = None
        self.volume: float = DEFAULT_VOLUME
        self.loop_mode: str = LoopMode.OFF
        self.autoplay: bool = False
        self.mode_24_7: bool = False
        self.filter_name: str = "none"
        self.seek_offset: int = 0

        self.started_at: float = 0.0
        self.paused_at: float = 0.0
        self.paused_total: float = 0.0

        self.play_lock = asyncio.Lock()
        self.task: Optional[asyncio.Task] = None
        self.idle_task: Optional[asyncio.Task] = None
        self.finished = asyncio.Event()
        self.generation: int = 0
        self._interrupt_reason: Optional[str] = None
        self.channel: Optional[discord.abc.Messageable] = None
        self.last_voice_channel_id: Optional[int] = None
        self.panel_message: Optional[discord.Message] = None
        self.panel_lock = asyncio.Lock()
        self._recovering: bool = False
        self._anim_tick: int = 0
        self._panel_notice: str = ""
        self._last_panel_edit_at: float = 0.0

    def elapsed(self) -> int:
        if not self.started_at or not self.current:
            return 0
        end = self.paused_at or time.monotonic()
        return max(0, int((end - self.started_at - self.paused_total) + self.seek_offset))

    def mark_pause(self):
        if not self.paused_at:
            self.paused_at = time.monotonic()

    def mark_resume(self):
        if self.paused_at:
            self.paused_total += time.monotonic() - self.paused_at
            self.paused_at = 0.0

    def cancel_idle_timer(self):
        if self.idle_task and not self.idle_task.done():
            self.idle_task.cancel()
        self.idle_task = None

    def schedule_idle_disconnect(self):
        self.cancel_idle_timer()
        if self.mode_24_7:
            return

        async def _idle_wait():
            try:
                await asyncio.sleep(IDLE_DISCONNECT_SECONDS)
                if self.mode_24_7 or self.current or self.queue:
                    return
                voice = self.guild.voice_client
                if voice and voice.is_connected():
                    if self.channel:
                        try:
                            await self.channel.send(
                                embed=make_embed(description="🌙 Left the voice channel after being idle. Use `/247` to stay connected 24/7."),
                                delete_after=20,
                            )
                        except discord.HTTPException:
                            pass
                    await self.bot._voice_manager.disconnect_clean(self.guild)
                    await self.update_panel()
            except asyncio.CancelledError:
                pass

        self.idle_task = asyncio.create_task(_idle_wait())

    def start(self):
        self.cancel_idle_timer()
        if not self.task or self.task.done():
            self.task = asyncio.create_task(self.worker())

    async def ensure_voice_connected(self, target_channel: discord.VoiceChannel) -> discord.VoiceClient:
        try:
            voice = await self.bot._voice_manager.ensure_connected(self.guild, target_channel)
            self.last_voice_channel_id = target_channel.id
            return voice
        except VoiceConnectionFailure as err:
            raise ExtractionError(str(err), permanent=err.permanent) from None

    async def pause_worker_preserving_queue(self):
        self.cancel_idle_timer()
        if self.current:
            self.seek_offset = self.elapsed()
            self.queue.appendleft(self.current)
            self.current = None
        self.generation += 1
        self._interrupt_reason = "stop"
        if self.task and not self.task.done():
            self.task.cancel()
        self.task = None

    async def stop_and_clear(self):
        self.generation += 1
        self._interrupt_reason = "stop"
        self.queue.clear()
        self.seek_offset = 0
        voice = self.guild.voice_client
        if voice and (voice.is_playing() or voice.is_paused()):
            voice.stop()
        await self.update_panel()

    async def shutdown_cleanup(self):
        self.cancel_idle_timer()
        self.generation += 1
        self._interrupt_reason = "stop"
        self.queue.clear()
        self.current = None
        if self.task and not self.task.done():
            self.task.cancel()
        self.task = None

    @staticmethod
    def _build_ffmpeg_before_options(headers: Dict[str, str], protocol: str, seek_offset: int) -> str:
        parts = ["-nostdin"]
        if protocol in ("http", "https"):
            parts.extend(["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"])
        ua = headers.get("User-Agent")
        if ua:
            parts.extend(["-user_agent", shlex.quote(ua)])
        extra_hdrs = [f"{hk}: {headers[hk]}" for hk in ("Referer", "Origin") if headers.get(hk)]
        if extra_hdrs:
            parts.extend(["-headers", shlex.quote("\r\n".join(extra_hdrs) + "\r\n")])
        if seek_offset > 0:
            parts.extend(["-ss", str(seek_offset)])
        return " ".join(parts)

    async def worker(self):
        try:
            repeat_current = False
            while self.queue or (repeat_current and self.current):
                generation = self.generation
                self._interrupt_reason = None

                if repeat_current and self.current:
                    repeat_current = False
                else:
                    self.current = self.queue.popleft()
                    if not self.history or self.history[0] is not self.current:
                        self.history.appendleft(self.current)

                source: Optional[discord.AudioSource] = None
                stderr_file = None
                played_started_ok = False

                try:
                    voice: Optional[discord.VoiceClient] = self.guild.voice_client
                    if not voice or not voice.is_connected():
                        for _ in range(8):
                            await asyncio.sleep(0.5)
                            voice = self.guild.voice_client
                            if voice and voice.is_connected():
                                break
                    if not voice or not voice.is_connected():
                        if self.current:
                            self.queue.appendleft(self.current)
                            self.current = None
                        break

                    if not ensure_opus_loaded():
                        raise RuntimeError("libopus is not loaded; cannot encode Discord voice audio.")

                    try:
                        stream_url, headers, protocol = await resolve_track_stream(self.current)
                    except ExtractionError as ext_err:
                        fallback_cats = ("youtube_verification", "cookies_invalid", "age_restricted", "http_403", "outdated_ytdlp", "unavailable", "generic")
                        if YTDLP_SEARCH_FALLBACK and self.current and not self.current.fallback_attempted and ext_err.category in fallback_cats:
                            chosen, candidates, notice = await resolve_track_fallback(self.current, include_youtube=False)
                            if chosen:
                                resolved_ok = False
                                last_cand_err: Optional[Exception] = None
                                for cand in candidates:
                                    try:
                                        self.current = cand
                                        stream_url, headers, protocol = await resolve_track_stream(self.current)
                                        resolved_ok = True
                                        break
                                    except ExtractionError as cand_err:
                                        last_cand_err = cand_err
                                if not resolved_ok:
                                    raise (last_cand_err or ext_err)
                                if self.channel:
                                    try:
                                        view = AlternativeTrackSelectView(self.bot, candidates) if len(candidates) > 1 else None
                                        await self.channel.send(embed=info_embed(notice), view=view, delete_after=45)
                                    except discord.HTTPException:
                                        pass
                            else:
                                raise
                        else:
                            raise

                    if generation != self.generation:
                        self.current = None
                        continue

                    executable = find_ffmpeg()
                    if not executable:
                        raise RuntimeError("FFmpeg not found. Install system `ffmpeg` or `imageio-ffmpeg`.")

                    before_opts = self._build_ffmpeg_before_options(headers, protocol, self.seek_offset)
                    audio_filter = AUDIO_FILTERS.get(self.filter_name, "")
                    ffmpeg_opts = "-vn" + (f' -af "{audio_filter}"' if audio_filter else "")

                    stderr_file = tempfile.TemporaryFile(mode="w+b")
                    raw_source = discord.FFmpegPCMAudio(
                        stream_url,
                        executable=executable,
                        stderr=stderr_file,
                        before_options=before_opts,
                        options=ffmpeg_opts,
                    )
                    source = discord.PCMVolumeTransformer(raw_source, volume=self.volume)

                    self.started_at = time.monotonic()
                    self.paused_at = 0.0
                    self.paused_total = 0.0
                    self.finished.clear()

                    loop = asyncio.get_running_loop()
                    playback_errors: List[Exception] = []

                    def _after_playback(error):
                        if error:
                            playback_errors.append(error)
                            logger.error("Voice playback error in %s: %s", self.guild.name, error)
                        loop.call_soon_threadsafe(self.finished.set)

                    if voice.is_playing() or voice.is_paused():
                        voice.stop()

                    voice_conn = getattr(voice, "_connection", None)
                    if voice_conn is not None and getattr(voice_conn, "dave_protocol_version", 0) > 0:
                        for _ in range(60):
                            if getattr(voice_conn, "can_encrypt", False):
                                break
                            await asyncio.sleep(0.05)

                    me_voice = self.guild.me.voice if self.guild and self.guild.me else None
                    if me_voice and (me_voice.mute or me_voice.suppress) and self.channel:
                        try:
                            await self.channel.send(
                                embed=info_embed("⚠️ I am currently server-muted or suppressed in this voice channel — unmute/promote me to hear audio."),
                                delete_after=20,
                            )
                        except discord.HTTPException:
                            pass

                    voice.play(source, after=_after_playback, bitrate=128, signal_type="music")
                    played_started_ok = True
                    logger.info("Playing in %s: %s", self.guild.name, self.current.title)

                    await asyncio.sleep(0.0)
                    if (time.monotonic() - self._last_panel_edit_at) >= 1.5 or not self.panel_message:
                        await self.update_panel()
                    await self.finished.wait()

                    ffmpeg_diag = ""
                    if stderr_file:
                        try:
                            stderr_file.seek(0)
                            ffmpeg_diag = stderr_file.read().decode("utf-8", errors="replace").strip()
                        except Exception:
                            pass

                    elapsed_secs = time.monotonic() - self.started_at
                    if playback_errors or (ffmpeg_diag and elapsed_secs < 2.0 and self._interrupt_reason is None and (self.current.duration or 0) > 5):
                        logger.error("FFmpeg stream issue in %s for '%s': %s", self.guild.name, self.current.title, ffmpeg_diag[-400:] or playback_errors[0])
                        if self.channel and self._interrupt_reason is None:
                            await self.channel.send(
                                embed=error_embed(f"Audio stream interrupted for **{discord.utils.escape_markdown(self.current.title)[:100]}**. Skipping to next."),
                                delete_after=15,
                            )

                    if self._interrupt_reason != "restart":
                        self.seek_offset = 0

                    if self._interrupt_reason is None and generation == self.generation:
                        if self.loop_mode == LoopMode.TRACK:
                            repeat_current = True
                        elif self.loop_mode == LoopMode.QUEUE:
                            self.queue.append(self.current)
                    elif self._interrupt_reason == "skip" and self.loop_mode == LoopMode.QUEUE and generation == self.generation:
                        self.queue.append(self.current)

                    if not repeat_current and not self.queue and self.autoplay and self.loop_mode == LoopMode.OFF and self._interrupt_reason in (None, "skip") and generation == self.generation:
                        await self._queue_autoplay_next()

                except Exception as play_err:
                    if source is not None and not played_started_ok:
                        try:
                            source.cleanup()
                        except Exception:
                            pass
                    logger.exception("Playback error in %s: %s", self.guild.name, play_err)
                    if self.channel:
                        await self.channel.send(
                            embed=error_embed(f"Could not play **{discord.utils.escape_markdown(self.current.title) if self.current else 'track'}**: {str(play_err)[:220]}"),
                            delete_after=20,
                        )
                    self.seek_offset = 0
                    await asyncio.sleep(1.0)
                finally:
                    if stderr_file is not None:
                        try:
                            stderr_file.close()
                        except Exception:
                            pass

                if not repeat_current:
                    self.current = None
                    self._panel_notice = ""
        finally:
            self.current = None
            self.task = None
            self._interrupt_reason = None
            self._panel_notice = ""
            await self.update_panel()
            if not self.queue and not self.mode_24_7 and not self._recovering:
                self.schedule_idle_disconnect()

    async def _queue_autoplay_next(self):
        if not self.current:
            return
        try:
            search_str = f"{self.current.author} {self.current.title} music"[:180].strip()
            res = None
            provider = "youtube"
            try:
                res = await async_extract_info(f"ytsearch10:{search_str}", extra_opts={"extract_flat": True, "noplaylist": False})
            except ExtractionError:
                if YTDLP_SEARCH_FALLBACK:
                    provider = "soundcloud"
                    res = await async_extract_info(f"scsearch10:{search_str}", extra_opts={"extract_flat": True, "noplaylist": False})
                else:
                    raise

            recent_titles = {t.title.casefold().strip() for t in self.history}
            for item in (res or {}).get("entries") or []:
                if not item:
                    continue
                t_title = item.get("title") or ""
                if not t_title or t_title.casefold().strip() in recent_titles:
                    continue
                if provider == "youtube":
                    vid = item.get("id") or ""
                    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                        continue
                    v_url = f"https://www.youtube.com/watch?v={vid}"
                    thumb = item.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
                else:
                    v_url = item.get("webpage_url") or item.get("url") or ""
                    if not v_url:
                        continue
                    thumb = item.get("thumbnail") or ""
                self.queue.append(Track(
                    title=t_title,
                    query=v_url,
                    requester="♾️ Autoplay",
                    duration=int(item.get("duration") or 0),
                    author=item.get("artist") or item.get("uploader") or item.get("channel") or "",
                    thumbnail=thumb,
                    webpage_url=v_url,
                    source_provider=provider,
                ))
                if self.channel:
                    await self.channel.send(
                        embed=make_embed(description=f"♾️ **Autoplay Next:** {discord.utils.escape_markdown(t_title)}"),
                        delete_after=15,
                    )
                break
        except Exception as exc:
            logger.debug("Autoplay lookup failed: %s", exc)

    def build_now_playing_embed(self, preview_track: Optional[Track] = None) -> discord.Embed:
        voice = self.guild.voice_client
        track = self.current or preview_track
        is_paused = bool(voice and voice.is_paused())
        is_playing = bool(voice and voice.is_playing()) or (preview_track is not None and not is_paused)

        if is_paused:
            self._anim_tick = (self._anim_tick + 1) % len(_ANIM_DISC_FRAMES)
            title_hdr = "⏸️  Playback Paused"
            status_badge = "⏸️ `PAUSED`"
            eq_line = "🔇 `─── paused ───` ⏸️"
            embed_color = discord.Color.from_rgb(250, 166, 26)
        elif is_playing and track:
            self._anim_tick = (self._anim_tick + 1) % 60
            disc = _ANIM_DISC_FRAMES[self._anim_tick % len(_ANIM_DISC_FRAMES)]
            eq_short = _ANIM_EQ_FRAMES[self._anim_tick % len(_ANIM_EQ_FRAMES)]
            eq_wide = _ANIM_WIDE_EQ_FRAMES[self._anim_tick % len(_ANIM_WIDE_EQ_FRAMES)]
            spark = _ANIM_SPARK_FRAMES[self._anim_tick % len(_ANIM_SPARK_FRAMES)]
            if self.autoplay:
                title_hdr = f"📻 {eq_short}  Radio • Now Playing"
                embed_color = discord.Color.from_rgb(255, 107, 107) if self._anim_tick % 2 == 0 else discord.Color.from_rgb(29, 185, 84)
            else:
                title_hdr = f"{eq_short}  Now Playing  {disc}"
                embed_color = discord.Color.from_rgb(29, 185, 84) if self._anim_tick % 2 == 0 else discord.Color.from_rgb(30, 215, 96)
            status_badge = f"▶️ `PLAYING` {disc}"
            eq_line = f"🔊 `{eq_wide}` {spark}"
        else:
            title_hdr = "🎧  Music Control Panel"
            status_badge = "⏹️ `READY`"
            eq_line = "🎵 `─── idle ───` 🎧"
            embed_color = discord.Color.from_rgb(88, 101, 242)

        if track:
            title_escaped = discord.utils.escape_markdown(track.title)[:160]
            web_url = track.webpage_url or "https://discord.com"
            duration = track.duration or 0
            elapsed = self.elapsed() if self.current else 0
            dur_label = format_clock(duration) if duration else "LIVE"
            rem_label = f" (-{format_clock(max(0, duration - elapsed))})" if duration else ""
            bar = progress_bar(elapsed, duration)
            artist_inline = discord.utils.escape_markdown(track.author)[:55] if track.author else "Unknown Artist"
            req_inline = discord.utils.escape_markdown(track.requester)[:40]
            source_icon = "🟠 SoundCloud" if track.source_provider == "soundcloud" else "🟢 Spotify" if track.source_provider == "spotify" else "🔴 YouTube"
            notice_line = f"\n{self._panel_notice}" if self._panel_notice else ""
            description = (
                f"### 🎶 [{title_escaped}]({web_url})\n"
                f"🎤 **{artist_inline}** • 👤 {req_inline} • {source_icon}\n\n"
                f"{status_badge}  {eq_line}\n"
                f"⏱️ `{format_clock(elapsed)}` {bar} `{dur_label}`{rem_label}"
                f"{notice_line}"
            )
        else:
            description = (
                "### 🎵 Queue is Ready\n"
                "Use `/play` or press **🔍 Search** below to start music.\n\n"
                f"{status_badge}  {eq_line}\n"
                f"⏱️ `00:00` {'─' * 14} `00:00`"
            )

        embed = make_embed(title=title_hdr, description=description, color=embed_color)
        if track and track.thumbnail and track.thumbnail.startswith("http"):
            embed.set_thumbnail(url=track.thumbnail)

        vol_pct = round(self.volume * 100)
        vol_icon = "🔇" if vol_pct == 0 else "🔈" if vol_pct < 35 else "🔉" if vol_pct < 85 else "🔊"
        loop_text = "🔂 `Track`" if self.loop_mode == LoopMode.TRACK else "🔁 `Queue`" if self.loop_mode == LoopMode.QUEUE else "➡️ `Off`"
        queue_summary = f"🎶 **{len(self.queue)}** upcoming\n⏭️ {discord.utils.escape_markdown(self.queue[0].title)[:40]}" if self.queue else "📭 Empty (`0`)"
        eq_label = self.filter_name.title() if self.filter_name != "none" else "Normal"

        embed.add_field(name=f"{vol_icon} Volume", value=f"`{vol_pct}%`", inline=True)
        embed.add_field(name="🔁 Loop", value=loop_text, inline=True)
        embed.add_field(name="🎛️ Equalizer", value=f"`{eq_label}`", inline=True)
        embed.add_field(name="♾️ Autoplay", value="🟢 `On`" if self.autoplay else "⚫ `Off`", inline=True)
        embed.add_field(name="🌙 24/7 Mode", value="🟢 `On`" if self.mode_24_7 else "⚫ `Off`", inline=True)
        embed.add_field(name="📜 Up Next", value=queue_summary, inline=True)
        return embed

    async def update_panel(self, move_to_bottom: bool = False):
        if not self.channel:
            return
        async with self.panel_lock:
            embed = self.build_now_playing_embed()
            view = MusicControlView(self.bot, player=self)
            try:
                if move_to_bottom and self.panel_message:
                    try:
                        await self.panel_message.delete()
                    except discord.HTTPException:
                        pass
                    self.panel_message = None
                if self.panel_message:
                    await self.panel_message.edit(embed=embed, view=view)
                else:
                    self.panel_message = await self.channel.send(embed=embed, view=view)
                self._last_panel_edit_at = time.monotonic()
            except discord.NotFound:
                try:
                    self.panel_message = await self.channel.send(embed=embed, view=view)
                    self._last_panel_edit_at = time.monotonic()
                except discord.HTTPException:
                    self.panel_message = None
            except discord.HTTPException:
                pass


_players: Dict[int, GuildPlayer] = {}


def get_guild_player(bot_ref: commands.Bot, guild: discord.Guild) -> GuildPlayer:
    if guild.id not in _players:
        _players[guild.id] = GuildPlayer(bot_ref, guild)
    return _players[guild.id]


async def require_same_voice(interaction: discord.Interaction) -> Tuple[discord.VoiceClient, GuildPlayer]:
    if not interaction.guild:
        raise ExtractionError("This command can only be used inside a server.", permanent=True)
    voice = interaction.guild.voice_client
    user_voice = interaction.user.voice.channel if interaction.user.voice else None
    if not voice or not voice.is_connected() or not voice.channel:
        raise ExtractionError("I am not connected to a voice channel.", permanent=True)
    if not user_voice or user_voice.id != voice.channel.id:
        raise ExtractionError(f"Join **{voice.channel.name}** first to control playback.", permanent=True)
    return voice, get_guild_player(interaction.client, interaction.guild)


# ==============================================================================
# 9. INTERACTIVE UI VIEWS & MODALS
# ==============================================================================
class QueuePaginatorView(discord.ui.View):
    def __init__(self, pages: List[discord.Embed], author_id: int, timeout: float = 120.0):
        super().__init__(timeout=timeout)
        self.pages = pages
        self.author_id = author_id
        self.index = 0
        self._sync_buttons()

    def _sync_buttons(self):
        self.prev_btn.disabled = (self.index == 0)
        self.next_btn.disabled = (self.index >= len(self.pages) - 1)
        self.page_btn.label = f"Page {self.index + 1}/{len(self.pages)}"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await safe_respond(interaction, embed=error_embed("Only the command author can flip queue pages."), ephemeral=True)
            return False
        return True

    @discord.ui.button(label="◀️ Prev", style=discord.ButtonStyle.secondary)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.index = max(0, self.index - 1)
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.pages[self.index], view=self)

    @discord.ui.button(label="Page 1/1", style=discord.ButtonStyle.secondary, disabled=True)
    async def page_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        pass

    @discord.ui.button(label="Next ▶️", style=discord.ButtonStyle.secondary)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.index = min(len(self.pages) - 1, self.index + 1)
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.pages[self.index], view=self)


class SearchModal(discord.ui.Modal, title="Search & Play Music"):
    query_input = discord.ui.TextInput(
        label="Song Title, Artist, or URL",
        placeholder="Song name, YouTube, Spotify, or SoundCloud link",
        min_length=1,
        max_length=400,
        required=True,
    )

    def __init__(self, bot_ref: commands.Bot):
        super().__init__()
        self.bot_ref = bot_ref

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True, ephemeral=False)
        try:
            if not interaction.guild or not interaction.user.voice or not interaction.user.voice.channel:
                await safe_respond(interaction, embed=error_embed("Join a voice channel first to play music."))
                return
            channel = interaction.user.voice.channel
            player = get_guild_player(self.bot_ref, interaction.guild)

            async with player.play_lock:
                vc = interaction.guild.voice_client
                if vc and vc.is_connected() and vc.channel and vc.channel.id == channel.id:
                    tracks, fallback_notice, alt_candidates = await extract_tracks_with_fallback(self.query_input.value, interaction.user.display_name)
                else:
                    _, (tracks, fallback_notice, alt_candidates) = await asyncio.gather(
                        player.ensure_voice_connected(channel),
                        extract_tracks_with_fallback(self.query_input.value, interaction.user.display_name),
                    )
                available = MAX_QUEUE - len(player.queue) - (1 if player.current else 0)
                if available <= 0:
                    await safe_respond(interaction, embed=error_embed(f"Queue is full (limit {MAX_QUEUE})."))
                    return
                queued = tracks[:available]
                player.channel = interaction.channel
                starts_now = (player.current is None and not player.queue)
                pos = len(player.queue) + 1
                player.queue.extend(queued)
                first = queued[0]

                if starts_now:
                    player._panel_notice = fallback_notice or (f"➕ Added **{len(queued)} tracks** to queue." if len(queued) > 1 else "")
                    player.start()
                    old_panel = player.panel_message
                    player.panel_message = None
                    if old_panel:
                        try:
                            await old_panel.delete()
                        except discord.HTTPException:
                            pass
                    msg = await interaction.followup.send(
                        embed=player.build_now_playing_embed(preview_track=first),
                        view=MusicControlView(self.bot_ref, player=player, preview_active=True),
                        wait=True,
                    )
                    player.panel_message = msg
                    player._last_panel_edit_at = time.monotonic()
                    if len(alt_candidates) > 1:
                        await interaction.followup.send(view=AlternativeTrackSelectView(self.bot_ref, alt_candidates, interaction.user.id), ephemeral=True)
                else:
                    embed = make_embed(
                        title="🎶 Added to Queue",
                        description=f"**[{discord.utils.escape_markdown(first.title)}]({first.webpage_url or 'https://discord.com'})** • `#{pos}` in queue",
                    )
                    if fallback_notice:
                        embed.add_field(name="🔄 Fallback Active", value=fallback_notice[:1024], inline=False)
                    if len(queued) > 1:
                        embed.add_field(name="➕ Playlist Added", value=f"{len(queued)} tracks", inline=True)
                    if first.thumbnail and first.thumbnail.startswith("http"):
                        embed.set_thumbnail(url=first.thumbnail)
                    alt_view = AlternativeTrackSelectView(self.bot_ref, alt_candidates, interaction.user.id) if len(alt_candidates) > 1 else None
                    await safe_respond(interaction, embed=embed, view=alt_view)
                    await player.update_panel()
        except Exception as exc:
            await safe_respond(interaction, embed=error_embed(f"Search failed: {str(exc)[:200]}"))


class FilterSelect(discord.ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(label="Normal (Reset)", value="none", emoji="🎧", description="Clear all DSP audio filters"),
            discord.SelectOption(label="Bass Boost", value="bassboost", emoji="🔊", description="Enhanced punchy sub-bass"),
            discord.SelectOption(label="Nightcore", value="nightcore", emoji="⚡", description="High pitch & 1.25x tempo boost"),
            discord.SelectOption(label="Slowed", value="slow", emoji="🌙", description="0.85x relaxed speed"),
            discord.SelectOption(label="Vaporwave", value="vaporwave", emoji="🌊", description="Retro 0.8x pitched nostalgia"),
            discord.SelectOption(label="8D Surround Audio", value="8d", emoji="🔄", description="Rotating surround pulsator"),
            discord.SelectOption(label="Karaoke", value="karaoke", emoji="🎤", description="Center vocal suppression"),
            discord.SelectOption(label="Treble Boost", value="treble", emoji="✨", description="Bright crisp highs"),
            discord.SelectOption(label="Soft Filter", value="soft", emoji="☁️", description="Warm lowpass filter"),
        ]
        super().__init__(placeholder="🎛️ Select Audio Equalizer / DSP Effect...", custom_id="music:filter_select", min_values=1, max_values=1, options=options, row=2)

    async def callback(self, interaction: discord.Interaction):
        try:
            voice, player = await require_same_voice(interaction)
        except ExtractionError as err:
            await safe_respond(interaction, embed=error_embed(str(err)), ephemeral=True)
            return
        choice = self.values[0]
        player.filter_name = choice
        if player.current and (voice.is_playing() or voice.is_paused()):
            player._interrupt_reason = "restart"
            player.seek_offset = player.elapsed()
            player.queue.appendleft(player.current)
            voice.stop()
            msg = f"🎛️ Applied **{choice.title()}**! Resuming track with effect."
        else:
            msg = f"🎛️ Filter set to **{choice.title()}**."
        await safe_respond(interaction, embed=success_embed(msg))
        await player.update_panel()


class MusicControlView(discord.ui.View):
    def __init__(self, bot_ref: commands.Bot, player: Optional[GuildPlayer] = None, *, preview_active: bool = False):
        super().__init__(timeout=None)
        self.bot = bot_ref
        self.add_item(FilterSelect())
        if player is not None:
            has_current = (player.current is not None) or preview_active
            voice = player.guild.voice_client if player.guild else None
            is_paused = bool(voice and voice.is_paused())
            self.toggle.disabled = not has_current
            if is_paused:
                self.toggle.label = "Resume"
                self.toggle.emoji = "▶️"
                self.toggle.style = discord.ButtonStyle.success
            else:
                self.toggle.label = "Pause"
                self.toggle.emoji = "⏸️"
                self.toggle.style = discord.ButtonStyle.primary
            self.skip.disabled = not has_current
            self.stop.disabled = (not has_current and not player.queue)
            can_prev = (len(player.history) >= 2) or (not has_current and len(player.history) >= 1)
            self.previous.disabled = not can_prev
            self.shuffle.disabled = (len(player.queue) < 2)
            self.autoplay_btn.style = discord.ButtonStyle.success if player.autoplay else discord.ButtonStyle.secondary
            self.mode247_btn.style = discord.ButtonStyle.success if player.mode_24_7 else discord.ButtonStyle.secondary

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        try:
            await require_same_voice(interaction)
            return True
        except ExtractionError as err:
            await safe_respond(interaction, embed=error_embed(str(err)), ephemeral=True)
            return False

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item):
        logger.debug("MusicControlView error: %s", error)
        await safe_respond(interaction, embed=error_embed("Control interaction failed. Run `/panel` to refresh."), ephemeral=True)

    @discord.ui.button(label="Pause / Resume", emoji="⏯️", style=discord.ButtonStyle.primary, custom_id="music:btn_toggle", row=0)
    async def toggle(self, interaction: discord.Interaction, button: discord.ui.Button):
        voice = interaction.guild.voice_client
        player = get_guild_player(self.bot, interaction.guild)
        if voice and voice.is_paused():
            voice.resume()
            player.mark_resume()
            await safe_respond(interaction, embed=success_embed("Resumed playback ▶️"))
        elif voice and voice.is_playing():
            voice.pause()
            player.mark_pause()
            await safe_respond(interaction, embed=success_embed("Paused playback ⏸️"))
        else:
            await safe_respond(interaction, embed=info_embed("Nothing is currently playing."))
        await player.update_panel()

    @discord.ui.button(label="Previous", emoji="⏮️", style=discord.ButtonStyle.secondary, custom_id="music:btn_prev", row=0)
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button):
        player = get_guild_player(self.bot, interaction.guild)
        voice = interaction.guild.voice_client
        if player.current and len(player.history) >= 2:
            prev_track = player.history[1]
            player._interrupt_reason = "restart"
            player.seek_offset = 0
            player.queue.appendleft(prev_track)
            if voice and (voice.is_playing() or voice.is_paused()):
                voice.stop()
            await safe_respond(interaction, embed=success_embed(f"Playing previous track: **{prev_track.title}** ⏮️"))
        elif not player.current and len(player.history) >= 1:
            prev_track = player.history[0]
            player.queue.appendleft(prev_track)
            player.start()
            await safe_respond(interaction, embed=success_embed(f"Playing previous track: **{prev_track.title}** ⏮️"))
        else:
            await safe_respond(interaction, embed=error_embed("No previous track found in history."))

    @discord.ui.button(label="Skip", emoji="⏭️", style=discord.ButtonStyle.secondary, custom_id="music:btn_skip", row=0)
    async def skip(self, interaction: discord.Interaction, button: discord.ui.Button):
        voice = interaction.guild.voice_client
        player = get_guild_player(self.bot, interaction.guild)
        if voice and (voice.is_playing() or voice.is_paused()):
            player._interrupt_reason = "skip"
            voice.stop()
            await safe_respond(interaction, embed=success_embed("Skipped to next track ⏭️"))
        else:
            await safe_respond(interaction, embed=error_embed("Nothing is playing to skip."))

    @discord.ui.button(label="Stop", emoji="⏹️", style=discord.ButtonStyle.danger, custom_id="music:btn_stop", row=0)
    async def stop(self, interaction: discord.Interaction, button: discord.ui.Button):
        player = get_guild_player(self.bot, interaction.guild)
        await player.stop_and_clear()
        await safe_respond(interaction, embed=success_embed("Stopped playback and cleared the queue ⏹️"))

    @discord.ui.button(label="Search", emoji="🔍", style=discord.ButtonStyle.success, custom_id="music:btn_search", row=0)
    async def search_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(SearchModal(self.bot))

    @discord.ui.button(label="Loop", emoji="🔁", style=discord.ButtonStyle.secondary, custom_id="music:btn_loop", row=1)
    async def loop_toggle(self, interaction: discord.Interaction, button: discord.ui.Button):
        player = get_guild_player(self.bot, interaction.guild)
        if player.loop_mode == LoopMode.OFF:
            player.loop_mode = LoopMode.TRACK
            msg = "🔂 Looping **current track**."
        elif player.loop_mode == LoopMode.TRACK:
            player.loop_mode = LoopMode.QUEUE
            msg = "🔁 Looping **entire queue**."
        else:
            player.loop_mode = LoopMode.OFF
            msg = "➡️ Loop mode **disabled**."
        await safe_respond(interaction, embed=success_embed(msg))
        await player.update_panel()

    @discord.ui.button(label="Shuffle", emoji="🔀", style=discord.ButtonStyle.secondary, custom_id="music:btn_shuffle", row=1)
    async def shuffle(self, interaction: discord.Interaction, button: discord.ui.Button):
        player = get_guild_player(self.bot, interaction.guild)
        if len(player.queue) < 2:
            await safe_respond(interaction, embed=error_embed("Need at least 2 tracks in queue to shuffle."))
            return
        items = list(player.queue)
        random.shuffle(items)
        player.queue = deque(items)
        await safe_respond(interaction, embed=success_embed(f"Shuffled **{len(items)}** songs in queue 🔀"))
        await player.update_panel()

    @discord.ui.button(label="Vol -10%", emoji="🔉", style=discord.ButtonStyle.secondary, custom_id="music:btn_voldown", row=1)
    async def vol_down(self, interaction: discord.Interaction, button: discord.ui.Button):
        player = get_guild_player(self.bot, interaction.guild)
        player.volume = max(0.0, round(player.volume - 0.1, 2))
        voice = interaction.guild.voice_client
        if voice and isinstance(voice.source, discord.PCMVolumeTransformer):
            voice.source.volume = player.volume
        await safe_respond(interaction, embed=success_embed(f"Volume adjusted to **{round(player.volume * 100)}%** 🔉"))
        await player.update_panel()

    @discord.ui.button(label="Vol +10%", emoji="🔊", style=discord.ButtonStyle.secondary, custom_id="music:btn_volup", row=1)
    async def vol_up(self, interaction: discord.Interaction, button: discord.ui.Button):
        player = get_guild_player(self.bot, interaction.guild)
        player.volume = min(2.0, round(player.volume + 0.1, 2))
        voice = interaction.guild.voice_client
        if voice and isinstance(voice.source, discord.PCMVolumeTransformer):
            voice.source.volume = player.volume
        await safe_respond(interaction, embed=success_embed(f"Volume adjusted to **{round(player.volume * 100)}%** 🔊"))
        await player.update_panel()

    @discord.ui.button(label="Queue", emoji="📜", style=discord.ButtonStyle.primary, custom_id="music:btn_queue", row=1)
    async def show_queue_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        player = get_guild_player(self.bot, interaction.guild)
        if not player.queue:
            now_line = f"\n\n**Currently Playing:** {discord.utils.escape_markdown(player.current.title)}" if player.current else ""
            await safe_respond(interaction, embed=info_embed(f"Queue is currently empty.{now_line}"))
            return
        lines = [f"`#{i}` **[{discord.utils.escape_markdown(t.title[:55])}]({t.webpage_url or 'https://discord.com'})** ({format_clock(t.duration)})" for i, t in enumerate(player.queue, 1)]
        embed = make_embed(title=f"📜 Server Queue ({len(player.queue)} songs)", description="\n".join(lines[:12]))
        if len(player.queue) > 12:
            footer_txt = f"Showing top 12 of {len(player.queue)}" + (f" • {FOOTER_TEXT}" if FOOTER_TEXT else "")
            embed.set_footer(text=footer_txt)
        await safe_respond(interaction, embed=embed)

    @discord.ui.button(label="Autoplay", emoji="♾️", style=discord.ButtonStyle.secondary, custom_id="music:btn_autoplay", row=3)
    async def autoplay_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        player = get_guild_player(self.bot, interaction.guild)
        player.autoplay = not player.autoplay
        await safe_respond(interaction, embed=success_embed(f"Autoplay: **{'On 🟢' if player.autoplay else 'Off ⚫'}**"), ephemeral=True)
        await player.update_panel()

    @discord.ui.button(label="24/7", emoji="🌙", style=discord.ButtonStyle.secondary, custom_id="music:btn_247", row=3)
    async def mode247_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        player = get_guild_player(self.bot, interaction.guild)
        player.mode_24_7 = not player.mode_24_7
        if player.mode_24_7:
            player.cancel_idle_timer()
        elif not player.current and not player.queue:
            player.schedule_idle_disconnect()
        await safe_respond(interaction, embed=success_embed(f"24/7 Mode: **{'On 🟢' if player.mode_24_7 else 'Off ⚫'}**"), ephemeral=True)
        await player.update_panel()

    @discord.ui.button(label="Refresh", emoji="🔄", style=discord.ButtonStyle.secondary, custom_id="music:btn_refresh", row=3)
    async def refresh_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        player = get_guild_player(self.bot, interaction.guild)
        await interaction.response.defer(ephemeral=True)
        await player.update_panel()
        await safe_respond(interaction, embed=success_embed("Music Panel refreshed 🔄"), ephemeral=True)


# ==============================================================================
# 10. BOT CLASS & VOICE EVENTS (NO MAINTENANCE DMS / NO UDP FALSE ALARMS)
# ==============================================================================
intents = discord.Intents.default()
intents.guilds = True
intents.voice_states = True
intents.message_content = False


class MusicBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix=commands.when_mentioned, intents=intents, help_command=None)
        self._views_registered = False
        self._commands_synced = False
        self._voice_manager = VoiceConnectionManager(self, ensure_opus_loaded)

    async def setup_hook(self):
        if not self._views_registered:
            self.add_view(MusicControlView(self))
            self._views_registered = True

    async def on_ready(self):
        logger.info("Logged in as %s (ID: %s) | Servers: %d", self.user.name, self.user.id, len(self.guilds))
        await self.change_presence(
            status=discord.Status.online,
            activity=discord.Activity(type=discord.ActivityType.listening, name="/play 🎶 | /radio 📻"),
        )
        if not self._commands_synced:
            try:
                synced = await self.tree.sync()
                self._commands_synced = True
                logger.info("Synchronized %d slash commands.", len(synced))
            except Exception as exc:
                logger.warning("Failed syncing slash commands: %s", exc)
        if not panel_update_task.is_running():
            panel_update_task.start()

    async def close(self):
        if panel_update_task.is_running():
            panel_update_task.cancel()
        for guild_id in list(_players.keys()):
            self._voice_manager.mark_intentional_disconnect(guild_id)
        for p in list(_players.values()):
            await p.shutdown_cleanup()
        for vc in list(self.voice_clients):
            try:
                await vc.disconnect(force=True)
            except Exception:
                pass
        await spotify_resolver.close()
        await super().close()


bot = MusicBot()


@tasks.loop(seconds=5)
async def panel_update_task():
    for player in list(_players.values()):
        vc = player.guild.voice_client if player.guild else None
        if player.current and player.panel_message and vc and vc.is_playing():
            try:
                await player.update_panel()
            except discord.HTTPException:
                pass


@panel_update_task.before_loop
async def before_panel_update():
    await bot.wait_until_ready()


@bot.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    if not member.guild:
        return
    player = get_guild_player(bot, member.guild)

    if bot.user and member.id == bot.user.id:
        if before.channel and not after.channel:
            if bot._voice_manager.consume_intentional_disconnect(member.guild.id):
                await player.shutdown_cleanup()
                await player.update_panel()
                return
            if not (player.current or player.queue or player.mode_24_7):
                await player.shutdown_cleanup()
                await player.update_panel()
                return

            player._recovering = True
            await player.pause_worker_preserving_queue()
            target_ch_id = before.channel.id

            def _should_recover() -> bool:
                ch = member.guild.get_channel(target_ch_id)
                if not ch:
                    return False
                if player.mode_24_7:
                    return True
                return len([m for m in ch.members if not m.bot]) > 0 and bool(player.queue or player.current)

            async def _on_recovered(vc: discord.VoiceClient):
                player._recovering = False
                player.last_voice_channel_id = vc.channel.id if vc.channel else target_ch_id
                if player.queue:
                    player.start()
                await player.update_panel()

            async def _on_give_up(reason: str):
                player._recovering = False
                await player.shutdown_cleanup()
                await player.update_panel()
                if player.channel:
                    try:
                        await player.channel.send(embed=error_embed(f"Voice connection lost ({reason})."), delete_after=20)
                    except discord.HTTPException:
                        pass

            bot._voice_manager.schedule_recovery(
                member.guild, target_ch_id,
                on_reconnected=_on_recovered, on_give_up=_on_give_up, check_should_recover=_should_recover,
            )
        elif before.channel and after.channel and before.channel.id != after.channel.id:
            player.last_voice_channel_id = after.channel.id
        return

    voice = member.guild.voice_client
    if not voice or not voice.channel or player.mode_24_7:
        return
    if len([m for m in voice.channel.members if not m.bot]) == 0:
        if player.channel:
            try:
                await player.channel.send(
                    embed=make_embed(description="👋 Everyone left the voice channel. Disconnected to save resources. (Use `/247` to stay connected)."),
                    delete_after=15,
                )
            except discord.HTTPException:
                pass
        await player.shutdown_cleanup()
        await bot._voice_manager.disconnect_clean(member.guild)
        await player.update_panel()


# ==============================================================================
# 11. USER SLASH COMMANDS
# ==============================================================================
@bot.tree.command(name="play", description="🎵 Play a song, playlist, or search query")
@app_commands.describe(query="Song name, artist, YouTube, Spotify, or SoundCloud link")
@app_commands.guild_only()
async def play_slash(interaction: discord.Interaction, query: str):
    await interaction.response.defer(thinking=True, ephemeral=False)
    try:
        if not interaction.user.voice or not interaction.user.voice.channel:
            await safe_respond(interaction, embed=error_embed("Join a voice channel first to play music!"))
            return
        channel = interaction.user.voice.channel
        player = get_guild_player(bot, interaction.guild)

        async with player.play_lock:
            vc = interaction.guild.voice_client
            if vc and vc.is_connected() and vc.channel and vc.channel.id == channel.id:
                tracks, fallback_notice, alt_candidates = await extract_tracks_with_fallback(query, interaction.user.display_name)
            else:
                _, (tracks, fallback_notice, alt_candidates) = await asyncio.gather(
                    player.ensure_voice_connected(channel),
                    extract_tracks_with_fallback(query, interaction.user.display_name),
                )

            available = MAX_QUEUE - len(player.queue) - (1 if player.current else 0)
            if available <= 0:
                await safe_respond(interaction, embed=error_embed(f"Queue is full (limit {MAX_QUEUE})."))
                return

            queued = tracks[:available]
            player.channel = interaction.channel
            starts_now = (player.current is None and not player.queue)
            pos = len(player.queue) + 1
            player.queue.extend(queued)
            first = queued[0]

            if starts_now:
                player._panel_notice = fallback_notice or (f"➕ Added **{len(queued)} tracks** to queue." if len(queued) > 1 else "")
                player.start()
                old_panel = player.panel_message
                player.panel_message = None
                if old_panel:
                    try:
                        await old_panel.delete()
                    except discord.HTTPException:
                        pass
                msg = await interaction.followup.send(
                    embed=player.build_now_playing_embed(preview_track=first),
                    view=MusicControlView(bot, player=player, preview_active=True),
                    wait=True,
                )
                player.panel_message = msg
                player._last_panel_edit_at = time.monotonic()
                if len(alt_candidates) > 1:
                    await interaction.followup.send(view=AlternativeTrackSelectView(bot, alt_candidates, interaction.user.id), ephemeral=True)
            else:
                embed = make_embed(
                    title="🎶 Added to Queue",
                    description=f"**[{discord.utils.escape_markdown(first.title)}]({first.webpage_url or 'https://discord.com'})**",
                )
                if fallback_notice:
                    embed.add_field(name="🔄 Fallback", value=fallback_notice[:1024], inline=False)
                if first.author:
                    embed.add_field(name="👤 Artist", value=discord.utils.escape_markdown(first.author)[:50], inline=True)
                if first.duration:
                    embed.add_field(name="⏱️ Duration", value=format_clock(first.duration), inline=True)
                embed.add_field(name="📜 Position", value=f"#{pos}", inline=True)
                if len(queued) > 1:
                    embed.add_field(name="➕ Playlist Added", value=f"{len(queued)} tracks", inline=True)
                if first.thumbnail and first.thumbnail.startswith("http"):
                    embed.set_thumbnail(url=first.thumbnail)

                alt_view = AlternativeTrackSelectView(bot, alt_candidates, interaction.user.id) if len(alt_candidates) > 1 else None
                await safe_respond(interaction, embed=embed, view=alt_view)
                await player.update_panel()
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)))
    except Exception as exc:
        logger.exception("Play command error: %s", exc)
        await safe_respond(interaction, embed=error_embed(f"Could not load audio: {str(exc)[:200]}"))


@bot.tree.command(name="join", description="🔊 Connect the bot to your voice channel")
@app_commands.guild_only()
async def join_slash(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    try:
        if not interaction.user.voice or not interaction.user.voice.channel:
            await safe_respond(interaction, embed=error_embed("Join a voice channel first."))
            return
        player = get_guild_player(bot, interaction.guild)
        async with player.play_lock:
            voice = await player.ensure_voice_connected(interaction.user.voice.channel)
            player.channel = interaction.channel
        await safe_respond(interaction, embed=success_embed(f"Connected to **{voice.channel.name}**!"))
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)))


@bot.tree.command(name="pause", description="⏸️ Pause the current song")
@app_commands.guild_only()
async def pause_slash(interaction: discord.Interaction):
    try:
        voice, player = await require_same_voice(interaction)
        if not voice.is_playing():
            await safe_respond(interaction, embed=error_embed("Nothing is currently playing."))
            return
        voice.pause()
        player.mark_pause()
        await safe_respond(interaction, embed=success_embed("Playback paused ⏸️"))
        await player.update_panel()
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="resume", description="▶️ Resume paused playback")
@app_commands.guild_only()
async def resume_slash(interaction: discord.Interaction):
    try:
        voice, player = await require_same_voice(interaction)
        if not voice.is_paused():
            await safe_respond(interaction, embed=error_embed("Playback is not paused."))
            return
        voice.resume()
        player.mark_resume()
        await safe_respond(interaction, embed=success_embed("Playback resumed ▶️"))
        await player.update_panel()
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="skip", description="⏭️ Skip the current song")
@app_commands.guild_only()
async def skip_slash(interaction: discord.Interaction):
    try:
        voice, player = await require_same_voice(interaction)
        if not voice.is_playing() and not voice.is_paused():
            await safe_respond(interaction, embed=error_embed("Nothing is playing to skip."))
            return
        player._interrupt_reason = "skip"
        voice.stop()
        await safe_respond(interaction, embed=success_embed("Skipped to next track ⏭️"))
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="previous", description="⏮️ Play the previous song")
@app_commands.guild_only()
async def prev_slash(interaction: discord.Interaction):
    try:
        voice, player = await require_same_voice(interaction)
        if player.current and len(player.history) >= 2:
            prev_track = player.history[1]
            player._interrupt_reason = "restart"
            player.seek_offset = 0
            player.queue.appendleft(prev_track)
            if voice.is_playing() or voice.is_paused():
                voice.stop()
            await safe_respond(interaction, embed=success_embed(f"Playing previous track: **{prev_track.title}** ⏮️"))
        elif not player.current and len(player.history) >= 1:
            prev_track = player.history[0]
            player.queue.appendleft(prev_track)
            player.start()
            await safe_respond(interaction, embed=success_embed(f"Playing previous track: **{prev_track.title}** ⏮️"))
        else:
            await safe_respond(interaction, embed=error_embed("No previous track in history."))
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="stop", description="⏹️ Stop playback and clear the queue")
@app_commands.guild_only()
async def stop_slash(interaction: discord.Interaction):
    try:
        _, player = await require_same_voice(interaction)
        await player.stop_and_clear()
        await safe_respond(interaction, embed=success_embed("Stopped playback and cleared the queue ⏹️"))
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="disconnect", description="👋 Disconnect the bot from voice chat")
@app_commands.guild_only()
async def disconnect_slash(interaction: discord.Interaction):
    try:
        _, player = await require_same_voice(interaction)
        await player.shutdown_cleanup()
        await bot._voice_manager.disconnect_clean(interaction.guild)
        await safe_respond(interaction, embed=success_embed("Disconnected from voice chat 👋"))
        await player.update_panel()
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="nowplaying", description="🎧 See what is currently playing")
@app_commands.guild_only()
async def nowplaying_slash(interaction: discord.Interaction):
    player = get_guild_player(bot, interaction.guild)
    if not player.current:
        await safe_respond(interaction, embed=info_embed("Nothing is currently playing."))
        return
    await safe_respond(interaction, embed=player.build_now_playing_embed(), view=MusicControlView(bot, player=player))


@bot.tree.command(name="queue", description="📜 View upcoming songs in the queue")
@app_commands.guild_only()
async def queue_slash(interaction: discord.Interaction):
    player = get_guild_player(bot, interaction.guild)
    if not player.queue:
        current_info = f"\n\n**Now Playing:** [{discord.utils.escape_markdown(player.current.title)}]({player.current.webpage_url or 'https://discord.com'})" if player.current else ""
        await safe_respond(interaction, embed=make_embed(title="📜 Server Music Queue", description=f"Queue is empty.{current_info}"))
        return

    per_page = 10
    queue_list = list(player.queue)
    pages: List[discord.Embed] = []
    for start in range(0, len(queue_list), per_page):
        chunk = queue_list[start:start + per_page]
        lines = [f"`#{idx}` **[{discord.utils.escape_markdown(t.title[:55])}]({t.webpage_url or 'https://discord.com'})** | `{format_clock(t.duration)}` (by {discord.utils.escape_markdown(t.requester)})" for idx, t in enumerate(chunk, start=start + 1)]
        embed = make_embed(title=f"📜 Music Queue ({len(queue_list)} songs)", description="\n".join(lines))
        if player.current:
            embed.add_field(name="🎧 Now Playing", value=f"{discord.utils.escape_markdown(player.current.title)[:100]} (`{format_clock(player.elapsed())}` / `{format_clock(player.current.duration)}`)", inline=False)
        pages.append(embed)

    if len(pages) == 1:
        await safe_respond(interaction, embed=pages[0])
    else:
        await safe_respond(interaction, embed=pages[0], view=QueuePaginatorView(pages, author_id=interaction.user.id))


@bot.tree.command(name="volume", description="🔊 Set playback volume (0-200)")
@app_commands.describe(level="Volume percentage between 0 and 200")
@app_commands.guild_only()
async def volume_slash(interaction: discord.Interaction, level: app_commands.Range[int, 0, 200]):
    try:
        voice, player = await require_same_voice(interaction)
        player.volume = level / 100.0
        if isinstance(voice.source, discord.PCMVolumeTransformer):
            voice.source.volume = player.volume
        await safe_respond(interaction, embed=success_embed(f"Volume adjusted to **{level}%** 🔊"))
        await player.update_panel()
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="seek", description="⏩ Jump to a specific position in the song")
@app_commands.describe(timestamp="Timestamp in seconds or mm:ss (e.g. 1:30 or 90)")
@app_commands.guild_only()
async def seek_slash(interaction: discord.Interaction, timestamp: str):
    try:
        voice, player = await require_same_voice(interaction)
        if not player.current:
            await safe_respond(interaction, embed=error_embed("Nothing is currently playing to seek."))
            return
        try:
            parts = timestamp.strip().split(":")
            if len(parts) == 1:
                seconds = int(parts[0])
            elif len(parts) == 2:
                seconds = int(parts[0]) * 60 + int(parts[1])
            elif len(parts) == 3:
                seconds = int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
            else:
                raise ValueError
        except ValueError:
            await safe_respond(interaction, embed=error_embed("Invalid format. Use `mm:ss` or seconds."))
            return

        if seconds < 0 or (player.current.duration and seconds > player.current.duration):
            await safe_respond(interaction, embed=error_embed(f"Timestamp out of bounds (Track length: `{format_clock(player.current.duration)}`)."))
            return

        player._interrupt_reason = "restart"
        player.seek_offset = seconds
        player.queue.appendleft(player.current)
        if voice.is_playing() or voice.is_paused():
            voice.stop()
        await safe_respond(interaction, embed=success_embed(f"Seeked to `{format_clock(seconds)}` ⏩"))
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="loop", description="🔁 Set track or queue loop mode")
@app_commands.choices(mode=[
    app_commands.Choice(name="Disable Loop", value="off"),
    app_commands.Choice(name="Repeat Single Track (🔂)", value="track"),
    app_commands.Choice(name="Repeat Entire Queue (🔁)", value="queue"),
])
@app_commands.guild_only()
async def loop_slash(interaction: discord.Interaction, mode: app_commands.Choice[str]):
    try:
        _, player = await require_same_voice(interaction)
        player.loop_mode = mode.value
        names = {"off": "Disabled", "track": "Track Repeat (🔂)", "queue": "Queue Repeat (🔁)"}
        await safe_respond(interaction, embed=success_embed(f"Loop mode set to **{names[mode.value]}**"))
        await player.update_panel()
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="shuffle", description="🔀 Shuffle the queue")
@app_commands.guild_only()
async def shuffle_slash(interaction: discord.Interaction):
    try:
        _, player = await require_same_voice(interaction)
        if len(player.queue) < 2:
            await safe_respond(interaction, embed=error_embed("Need at least 2 tracks in queue to shuffle."))
            return
        items = list(player.queue)
        random.shuffle(items)
        player.queue = deque(items)
        await safe_respond(interaction, embed=success_embed(f"Shuffled **{len(items)}** tracks 🔀"))
        await player.update_panel()
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="clear", description="🧹 Clear all upcoming songs")
@app_commands.guild_only()
async def clear_slash(interaction: discord.Interaction):
    try:
        _, player = await require_same_voice(interaction)
        count = len(player.queue)
        player.queue.clear()
        await safe_respond(interaction, embed=success_embed(f"Cleared **{count}** upcoming songs 🧹"))
        await player.update_panel()
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


async def _remove_position_autocomplete(interaction: discord.Interaction, current: str) -> List[app_commands.Choice[int]]:
    if not interaction.guild:
        return []
    player = get_guild_player(bot, interaction.guild)
    choices: List[app_commands.Choice[int]] = []
    cur = current.strip().lower()
    for idx, track in enumerate(player.queue, 1):
        label = f"#{idx} - {track.title}"[:95]
        if not cur or cur in str(idx) or cur in track.title.lower():
            choices.append(app_commands.Choice(name=label, value=idx))
        if len(choices) >= 25:
            break
    return choices


@bot.tree.command(name="remove", description="🗑️ Remove a song from the queue")
@app_commands.describe(position="Queue number to remove")
@app_commands.autocomplete(position=_remove_position_autocomplete)
@app_commands.guild_only()
async def remove_slash(interaction: discord.Interaction, position: int):
    try:
        _, player = await require_same_voice(interaction)
        if position < 1 or position > len(player.queue):
            await safe_respond(interaction, embed=error_embed(f"Invalid position (1 to {len(player.queue)})."))
            return
        removed = player.queue[position - 1]
        del player.queue[position - 1]
        await safe_respond(interaction, embed=success_embed(f"Removed `#{position}`: **{discord.utils.escape_markdown(removed.title)}** 🗑️"))
        await player.update_panel()
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="move", description="↕️ Move a queued track to a new position")
@app_commands.describe(from_pos="Current queue position", to_pos="Target queue position")
@app_commands.guild_only()
async def move_slash(interaction: discord.Interaction, from_pos: int, to_pos: int):
    try:
        _, player = await require_same_voice(interaction)
        q_len = len(player.queue)
        if from_pos < 1 or from_pos > q_len or to_pos < 1 or to_pos > q_len:
            await safe_respond(interaction, embed=error_embed(f"Positions must be between 1 and {q_len}."))
            return
        track = player.queue[from_pos - 1]
        del player.queue[from_pos - 1]
        player.queue.insert(to_pos - 1, track)
        await safe_respond(interaction, embed=success_embed(f"Moved **{discord.utils.escape_markdown(track.title)}** from `#{from_pos}` to `#{to_pos}`."))
        await player.update_panel()
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="filter", description="🎛️ Apply FFmpeg audio equalizer filters")
@app_commands.describe(name="Select an audio effect")
@app_commands.choices(name=[
    app_commands.Choice(name="None (Reset Normal)", value="none"),
    app_commands.Choice(name="Bass Boost", value="bassboost"),
    app_commands.Choice(name="Nightcore (Fast + High Pitch)", value="nightcore"),
    app_commands.Choice(name="Slowed (Downtempo)", value="slow"),
    app_commands.Choice(name="Vaporwave", value="vaporwave"),
    app_commands.Choice(name="8D Audio (Surround)", value="8d"),
    app_commands.Choice(name="Karaoke", value="karaoke"),
    app_commands.Choice(name="Treble Boost", value="treble"),
    app_commands.Choice(name="Soft Lowpass", value="soft"),
])
@app_commands.guild_only()
async def filter_slash(interaction: discord.Interaction, name: app_commands.Choice[str]):
    try:
        voice, player = await require_same_voice(interaction)
        player.filter_name = name.value
        if player.current and (voice.is_playing() or voice.is_paused()):
            player._interrupt_reason = "restart"
            player.seek_offset = player.elapsed()
            player.queue.appendleft(player.current)
            voice.stop()
            msg = f"Applied filter **{name.name}**! Resuming track with effect."
        else:
            msg = f"Filter set to **{name.name}**."
        await safe_respond(interaction, embed=success_embed(msg))
        await player.update_panel()
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="panel", description="🎛️ Post or refresh the interactive Music Panel")
@app_commands.guild_only()
async def panel_slash(interaction: discord.Interaction):
    player = get_guild_player(bot, interaction.guild)
    player.channel = interaction.channel
    await player.update_panel(move_to_bottom=True)
    await safe_respond(interaction, embed=success_embed("Interactive Music Panel posted below!"))


@bot.tree.command(name="247", description="🌙 Toggle 24/7 voice-channel mode")
@app_commands.guild_only()
async def mode_247_slash(interaction: discord.Interaction):
    player = get_guild_player(bot, interaction.guild)
    player.mode_24_7 = not player.mode_24_7
    if player.mode_24_7:
        player.cancel_idle_timer()
        status = "Enabled 🌙 (Bot stays connected 24/7)"
    else:
        status = "Disabled ⚪ (Auto-leaves when idle)"
        if not player.current and not player.queue:
            player.schedule_idle_disconnect()
    await safe_respond(interaction, embed=success_embed(f"24/7 Mode: **{status}**"))
    await player.update_panel()


@bot.tree.command(name="autoplay", description="♾️ Toggle smart autoplay recommendations")
@app_commands.guild_only()
async def autoplay_slash(interaction: discord.Interaction):
    player = get_guild_player(bot, interaction.guild)
    player.autoplay = not player.autoplay
    await safe_respond(interaction, embed=success_embed(f"Autoplay: **{'Enabled ✅' if player.autoplay else 'Disabled ⭕'}**"))
    await player.update_panel()


@bot.tree.command(name="lyrics", description="📝 Find lyrics for the current song or a query")
@app_commands.describe(query="Song title and artist (defaults to current track)")
@app_commands.guild_only()
async def lyrics_slash(interaction: discord.Interaction, query: Optional[str] = None):
    await interaction.response.defer(thinking=True)
    player = get_guild_player(bot, interaction.guild)
    target = query.strip() if query else (player.current.title if player.current else "")
    if not target:
        await safe_respond(interaction, embed=error_embed("Provide a song title: `/lyrics query:Song Name`."))
        return
    try:
        session = await spotify_resolver.get_session()
        async with session.get(f"https://lrclib.net/api/search?q={quote(target[:150])}", headers={"User-Agent": "DiscordMusicBot/2.1"}) as resp:
            if resp.status == 200:
                data = await resp.json()
                match = next((item for item in data if item.get("plainLyrics")), None)
                if match and match.get("plainLyrics"):
                    text = match["plainLyrics"]
                    if len(text) > 3900:
                        text = text[:3850] + "\n... [Truncated]"
                    embed = make_embed(title=f"📝 Lyrics: {match.get('trackName', target)} - {match.get('artistName', '')}", description=text)
                    embed.set_footer(text=f"Lyrics via LRCLIB" + (f" • {FOOTER_TEXT}" if FOOTER_TEXT else ""))
                    await safe_respond(interaction, embed=embed)
                    return
        await safe_respond(interaction, embed=error_embed(f"No lyrics found for **{discord.utils.escape_markdown(target)}**."))
    except Exception:
        await safe_respond(interaction, embed=error_embed("Lyrics service temporarily unreachable."))


@bot.tree.command(name="ping", description="🏓 Check bot latency")
async def ping_slash(interaction: discord.Interaction):
    vc = interaction.guild.voice_client if interaction.guild else None
    voice_line = f"\n**Voice Ping:** `{round(vc.latency * 1000)} ms`" if vc and vc.is_connected() else ""
    await safe_respond(interaction, embed=make_embed(title="🏓 Pong!", description=f"**WebSocket Ping:** `{round(bot.latency * 1000)} ms`{voice_line}\n**Host:** `{platform.system()} {platform.machine()}`"))


class SearchSelectView(discord.ui.View):
    def __init__(self, bot_ref: commands.Bot, results: List[Track], requester_id: int):
        super().__init__(timeout=90.0)
        self.bot_ref = bot_ref
        self.results = results[:8]
        self.requester_id = requester_id
        options = [
            discord.SelectOption(
                label=f"{i + 1}. {t.title[:80]}",
                description=f"{t.source_provider.title()} • {t.author[:35] or 'Unknown'} • {format_clock(t.duration)}"[:95],
                value=str(i),
            )
            for i, t in enumerate(self.results)
        ]
        sel = discord.ui.Select(placeholder="🎶 Choose a track to play...", options=options)
        sel.callback = self._on_pick
        self.add_item(sel)

    async def _on_pick(self, interaction: discord.Interaction):
        if interaction.user.id != self.requester_id:
            await safe_respond(interaction, embed=error_embed("Only the user who ran `/search` can pick."), ephemeral=True)
            return
        if not interaction.user.voice or not interaction.user.voice.channel:
            await safe_respond(interaction, embed=error_embed("Join a voice channel first."), ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        chosen = self.results[int(interaction.data["values"][0])]  # type: ignore[index]
        chosen.requester = interaction.user.display_name
        player = get_guild_player(self.bot_ref, interaction.guild)
        async with player.play_lock:
            await player.ensure_voice_connected(interaction.user.voice.channel)
            player.channel = interaction.channel
            starts_now = (player.current is None and not player.queue)
            pos = len(player.queue) + 1
            player.queue.append(chosen)
            if starts_now:
                player.start()
                old_panel = player.panel_message
                player.panel_message = None
                if old_panel:
                    try:
                        await old_panel.delete()
                    except discord.HTTPException:
                        pass
                msg = await interaction.followup.send(
                    embed=player.build_now_playing_embed(preview_track=chosen),
                    view=MusicControlView(self.bot_ref, player=player, preview_active=True),
                    wait=True,
                )
                player.panel_message = msg
                player._last_panel_edit_at = time.monotonic()
            else:
                await safe_respond(interaction, embed=success_embed(f"Added to queue `#{pos}`: **{discord.utils.escape_markdown(chosen.title)[:90]}**"))
                await player.update_panel()
        self.stop()


@bot.tree.command(name="search", description="🔍 Search songs and pick from results")
@app_commands.describe(query="Song name or artist to search")
@app_commands.guild_only()
async def search_slash(interaction: discord.Interaction, query: str):
    await interaction.response.defer(thinking=True)
    results = await search_alternative_tracks(query, interaction.user.display_name, limit=8, include_youtube=True)
    if not results:
        await safe_respond(interaction, embed=error_embed("No matching tracks found."))
        return
    yt_first = [t for t in results if t.source_provider == "youtube"] + [t for t in results if t.source_provider != "youtube"]
    for t in yt_first:
        t.fallback_attempted = False
    await safe_respond(interaction, embed=make_embed(title=f"🔍 Search Results: {query[:60]}", description="Select a song below to play or queue it."), view=SearchSelectView(bot, yt_first[:8], interaction.user.id))


@bot.tree.command(name="radio", description="📻 Start endless autoplay radio from a song or URL")
@app_commands.describe(seed="Seed song name, artist, YouTube, Spotify, or SoundCloud link")
@app_commands.guild_only()
async def radio_slash(interaction: discord.Interaction, seed: str):
    await interaction.response.defer(thinking=True)
    try:
        if not interaction.user.voice or not interaction.user.voice.channel:
            await safe_respond(interaction, embed=error_embed("Join a voice channel first to start radio."))
            return
        channel = interaction.user.voice.channel
        player = get_guild_player(bot, interaction.guild)
        async with player.play_lock:
            vc = interaction.guild.voice_client
            if vc and vc.is_connected() and vc.channel and vc.channel.id == channel.id:
                tracks, fallback_notice, _ = await extract_tracks_with_fallback(seed, interaction.user.display_name)
            else:
                _, (tracks, fallback_notice, _) = await asyncio.gather(
                    player.ensure_voice_connected(channel),
                    extract_tracks_with_fallback(seed, interaction.user.display_name),
                )
            player.autoplay = True
            player.channel = interaction.channel
            starts_now = (player.current is None and not player.queue)
            first = tracks[0]
            player.queue.extend(tracks[:MAX_QUEUE])
            if starts_now:
                player._panel_notice = fallback_notice or "📻 **Radio Mode ON** — endless related music enabled!"
                player.start()
                old_panel = player.panel_message
                player.panel_message = None
                if old_panel:
                    try:
                        await old_panel.delete()
                    except discord.HTTPException:
                        pass
                msg = await interaction.followup.send(
                    embed=player.build_now_playing_embed(preview_track=first),
                    view=MusicControlView(bot, player=player, preview_active=True),
                    wait=True,
                )
                player.panel_message = msg
                player._last_panel_edit_at = time.monotonic()
            else:
                await safe_respond(interaction, embed=success_embed(f"📻 Radio ON! Queued **{discord.utils.escape_markdown(first.title)[:90]}**."))
                await player.update_panel()
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)))


@bot.tree.command(name="replay", description="🔁 Replay the currently playing song")
@app_commands.guild_only()
async def replay_slash(interaction: discord.Interaction):
    try:
        voice, player = await require_same_voice(interaction)
        if not player.current:
            await safe_respond(interaction, embed=error_embed("Nothing is currently playing to replay."))
            return
        player._interrupt_reason = "restart"
        player.seek_offset = 0
        player.queue.appendleft(player.current)
        if voice.is_playing() or voice.is_paused():
            voice.stop()
        await safe_respond(interaction, embed=success_embed(f"Replaying **{discord.utils.escape_markdown(player.current.title)[:90]}** 🔁"))
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="jump", description="⏭️ Jump directly to a queued song")
@app_commands.describe(position="Queue number (1-based)")
@app_commands.autocomplete(position=_remove_position_autocomplete)
@app_commands.guild_only()
async def jump_slash(interaction: discord.Interaction, position: int):
    try:
        voice, player = await require_same_voice(interaction)
        if position < 1 or position > len(player.queue):
            await safe_respond(interaction, embed=error_embed(f"Invalid position (1 to {len(player.queue)})."))
            return
        items = list(player.queue)
        target = items.pop(position - 1)
        player.queue = deque([target] + items)
        player._interrupt_reason = "skip"
        if voice.is_playing() or voice.is_paused():
            voice.stop()
        else:
            player.start()
        await safe_respond(interaction, embed=success_embed(f"Jumping to `#{position}`: **{discord.utils.escape_markdown(target.title)[:90]}** ⏭️"))
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="history", description="🕘 View recently played songs")
@app_commands.guild_only()
async def history_slash(interaction: discord.Interaction):
    player = get_guild_player(bot, interaction.guild)
    if not player.history:
        await safe_respond(interaction, embed=info_embed("No songs played yet in this session."))
        return
    lines = [f"`{i}.` **[{discord.utils.escape_markdown(t.title[:55])}]({t.webpage_url or 'https://discord.com'})** `[{format_clock(t.duration)}]`" for i, t in enumerate(list(player.history)[:15], 1)]
    await safe_respond(interaction, embed=make_embed(title="🕘 Recently Played", description="\n".join(lines)))


@bot.tree.command(name="favorite", description="⭐ Save, list, play, or remove favorite songs")
@app_commands.choices(action=[
    app_commands.Choice(name="add", value="add"),
    app_commands.Choice(name="list", value="list"),
    app_commands.Choice(name="play", value="play"),
    app_commands.Choice(name="remove", value="remove"),
])
@app_commands.describe(name="Favorite name (for add/play/remove)")
@app_commands.guild_only()
async def favorite_slash(interaction: discord.Interaction, action: app_commands.Choice[str], name: Optional[str] = None):
    uid = str(interaction.user.id)
    if action.value == "add":
        player = get_guild_player(bot, interaction.guild)
        if not player.current:
            await safe_respond(interaction, embed=error_embed("Nothing is currently playing to save."), ephemeral=True)
            return
        fav_name = (name or player.current.title)[:45].strip()
        FAVORITES.setdefault(uid, [])
        FAVORITES[uid] = [f for f in FAVORITES[uid] if f.get("name", "").lower() != fav_name.lower()]
        FAVORITES[uid].append({"name": fav_name, "url": player.current.webpage_url or player.current.query, "title": player.current.title})
        _save_favorites(FAVORITES)
        await safe_respond(interaction, embed=success_embed(f"Saved favorite **{discord.utils.escape_markdown(fav_name)}** ⭐"))
    elif action.value == "list":
        favs = FAVORITES.get(uid, [])
        if not favs:
            await safe_respond(interaction, embed=info_embed("No saved favorites yet. Play a song and use `/favorite add`!"))
            return
        lines = [f"`{i + 1}.` **{discord.utils.escape_markdown(f['name'])}** — {discord.utils.escape_markdown(f.get('title', '')[:45])}" for i, f in enumerate(favs[:25])]
        await safe_respond(interaction, embed=make_embed(title="⭐ Your Favorites", description="\n".join(lines)))
    elif action.value == "play":
        if not name:
            await safe_respond(interaction, embed=error_embed("Provide the favorite name to play."), ephemeral=True)
            return
        match = next((f for f in FAVORITES.get(uid, []) if f.get("name", "").lower() == name.strip().lower()), None)
        if not match:
            await safe_respond(interaction, embed=error_embed(f"Favorite `{name}` not found."), ephemeral=True)
            return
        await play_slash.callback(interaction, match["url"])
    elif action.value == "remove":
        if not name:
            await safe_respond(interaction, embed=error_embed("Provide the favorite name to remove."), ephemeral=True)
            return
        favs = FAVORITES.get(uid, [])
        new_favs = [f for f in favs if f.get("name", "").lower() != name.strip().lower()]
        if len(new_favs) == len(favs):
            await safe_respond(interaction, embed=error_embed(f"Favorite `{name}` not found."), ephemeral=True)
            return
        FAVORITES[uid] = new_favs
        _save_favorites(FAVORITES)
        await safe_respond(interaction, embed=success_embed(f"Removed favorite **{discord.utils.escape_markdown(name)}** 🗑️"))


@bot.tree.command(name="help", description="📖 Show all music commands")
async def help_slash(interaction: discord.Interaction):
    embed = make_embed(
        title="🎶 Music Bot Commands",
        description="Use slash `/` commands or the interactive buttons on the Music Panel.",
        color=discord.Color.from_rgb(29, 185, 84),
    )
    embed.add_field(name="▶️ Playback", value="`/play` `/pause` `/resume` `/skip` `/previous` `/replay` `/stop` `/seek` `/nowplaying`", inline=False)
    embed.add_field(name="📻 Discovery", value="`/search` `/radio` `/autoplay` `/lyrics`", inline=False)
    embed.add_field(name="📜 Queue", value="`/queue` `/shuffle` `/jump` `/move` `/remove` `/clear` `/history`", inline=False)
    embed.add_field(name="🎛️ Controls & Favorites", value="`/volume` `/loop` `/filter` `/panel` `/247` `/favorite`", inline=False)
    embed.add_field(name="🔊 Voice & Utility", value="`/join` `/disconnect` `/ping` `/help`", inline=False)
    await safe_respond(interaction, embed=embed)


# ==============================================================================
# 12. SETUP WIZARD & ENTRYPOINT
# ==============================================================================
def run_interactive_setup() -> bool:
    import getpass

    print("Interactive Setup (.env — Token, Footer, Spotify)\nPress Enter to keep existing values.\n", flush=True)
    cur = _safe_env_read_dict(_ENV_PATH)
    updates: Dict[str, str] = {}

    has_tok = bool(cur.get("DISCORD_TOKEN") and cur.get("DISCORD_TOKEN") != "your_discord_bot_token_here")
    tok = getpass.getpass("Discord Bot Token (blank to keep existing): " if has_tok else "Discord Bot Token (required): ").strip()
    if tok:
        if len(tok) < 20 or any(c.isspace() for c in tok):
            print("[ERROR] Invalid DISCORD_TOKEN format.", flush=True)
            return False
        updates["DISCORD_TOKEN"] = tok
    elif not has_tok:
        print("[ERROR] DISCORD_TOKEN is required.", flush=True)
        return False

    foot = input(f"Optional Footer Text [{cur.get('FOOTER_TEXT', '')}]: ").strip()
    if foot:
        updates["FOOTER_TEXT"] = foot

    sp_id = input(f"Spotify Client ID (optional) [{cur.get('SPOTIFY_CLIENT_ID', '')}]: ").strip()
    if sp_id:
        updates["SPOTIFY_CLIENT_ID"] = sp_id
        sp_sec = getpass.getpass("Spotify Client Secret (optional): ").strip()
        if sp_sec:
            updates["SPOTIFY_CLIENT_SECRET"] = sp_sec

    _write_clean_env(updates)
    print(f"[OK] Saved clean configuration to {_ENV_PATH}", flush=True)
    return True


def _should_prefer_ipv4() -> bool:
    """Returns True when IPv4 reaches Discord but IPv6 fails/is unroutable (common in Docker/Pterodactyl/VPS)."""
    def _can_tcp(family: int) -> bool:
        try:
            infos = socket.getaddrinfo("gateway.discord.gg", 443, family=family, type=socket.SOCK_STREAM)
            if not infos:
                return False
            af, socktype, proto, _, sa = infos[0]
            with socket.socket(af, socktype, proto) as s:
                s.settimeout(1.5)
                s.connect(sa)
            return True
        except OSError:
            return False

    return _can_tcp(socket.AF_INET) and not _can_tcp(socket.AF_INET6)


async def main():
    if (not DISCORD_TOKEN or DISCORD_TOKEN == "your_discord_bot_token_here") and sys.stdin.isatty():
        if not run_interactive_setup():
            sys.exit(1)

    if not DISCORD_TOKEN or DISCORD_TOKEN == "your_discord_bot_token_here":
        logger.critical("DISCORD_TOKEN is missing! Set DISCORD_TOKEN in .env or run `python bot.py --setup`.")
        sys.exit(1)

    prefer_ipv4 = await asyncio.get_running_loop().run_in_executor(None, _should_prefer_ipv4)
    ffmpeg_path = find_ffmpeg()
    opus_ok = ensure_opus_loaded()
    cookies_path = discover_effective_cookies_path()
    logger.info(
        "Music Bot (Developer: Gamer Aditya) | Python %s | FFmpeg=%s | Opus=%s | Cookies=%s | Transport=%s",
        platform.python_version(),
        ffmpeg_path or "NOT FOUND",
        "OK" if opus_ok else "MISSING",
        Path(cookies_path).name if cookies_path else "Auto-Fallback",
        "IPv4-pinned" if prefer_ipv4 else "Dual-stack",
    )

    if SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET:
        await spotify_resolver._fetch_token()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, lambda: asyncio.create_task(bot.close()))
        except (NotImplementedError, AttributeError):
            pass

    try:
        async with bot:
            if prefer_ipv4:
                bot.http.connector = aiohttp.TCPConnector(family=socket.AF_INET)
            await bot.start(DISCORD_TOKEN)
    except discord.LoginFailure:
        logger.critical("Discord login failed: check DISCORD_TOKEN in .env.")
        sys.exit(1)
    finally:
        await spotify_resolver.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Clean Single-File Discord Music Bot")
    parser.add_argument("--setup", action="store_true", help="Configure Token, Footer, and Spotify in .env")
    parser.add_argument("--no-auto-install", action="store_true", help="Skip automatic pip checks at startup")
    cli_args = parser.parse_args()

    try:
        if cli_args.setup:
            sys.exit(0 if run_interactive_setup() else 1)
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
