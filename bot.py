"""
==============================================================================
HIGH-FIDELITY DISCORD MUSIC BOT
==============================================================================
Engineered for Linux KVM VPS, Pterodactyl/WispByte containers, Ubuntu/Debian,
and Python 3.10 - 3.14 environments.

Key Capabilities:
- System FFmpeg (/usr/bin/ffmpeg) with per-track stderr diagnostics & cleanup
- Explicit Linux Opus library loader + PyNaCl + DAVE E2EE voice compatibility
- Legitimate Spotify metadata resolution (cached OAuth token + Embed/oEmbed fallback)
- Resilient yt-dlp extraction with IPv4 enforcement, authorized cookies, & clear errors
- Per-guild isolated GuildPlayer with thread-safe callbacks & auto-recovery
- Premium public embeds, paginated /queue, autocomplete /remove, & persistent buttons
==============================================================================
"""

import os
import re
import sys
import json
import time
import glob
import shlex
import random
import shutil
import asyncio
import logging
from logging.handlers import RotatingFileHandler
import platform
import tempfile
import subprocess
import ctypes.util
from pathlib import Path
from collections import deque
from urllib.parse import urlparse, parse_qs, quote
from typing import Optional, List, Dict, Any, Tuple

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv
import yt_dlp

from network_diagnostics import (
    STATUS_FAIL,
    STATUS_PASS,
    STATUS_WARN,
    format_report_text,
    run_full_diagnostics,
)
from voice_manager import (
    DiagnosticVoiceClient,
    VoiceConnectionFailure,
    VoiceConnectionManager,
)

_ENV_PATH = Path(__file__).resolve().parent / ".env"
if _ENV_PATH.is_file():
    load_dotenv(dotenv_path=_ENV_PATH, interpolate=False)
else:
    load_dotenv(interpolate=False)


# ==============================================================================
# CONFIGURATION & ENVIRONMENT HELPERS
# ==============================================================================
def _clean_env_val(raw: str) -> str:
    val = (raw or "").strip()
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        val = val[1:-1]
    return val


def _parse_bool(value: str, default: bool = False) -> bool:
    if not value:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on", "y")


def _parse_default_volume(raw: str, default: float = 0.5) -> float:
    raw = (raw or "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
        # Accept either 0.0-2.0 float (if decimal used <= 2.0) or 0-200 percentage
        if "." in raw and 0.0 <= val <= 2.0:
            return round(val, 2)
        return round(max(0.0, min(200.0, val)) / 100.0, 2)
    except ValueError:
        return default


def _parse_int(raw: str, default: int, minimum: int, maximum: int) -> int:
    try:
        val = int((raw or "").strip())
        return max(minimum, min(maximum, val))
    except ValueError:
        return default


DISCORD_TOKEN = _clean_env_val(os.getenv("DISCORD_TOKEN", ""))
COMMAND_PREFIX = _clean_env_val(os.getenv("COMMAND_PREFIX", "/")) or "/"
SPOTIFY_CLIENT_ID = _clean_env_val(os.getenv("SPOTIFY_CLIENT_ID", ""))
SPOTIFY_CLIENT_SECRET = _clean_env_val(os.getenv("SPOTIFY_CLIENT_SECRET", ""))
FFMPEG_PATH_ENV = _clean_env_val(os.getenv("FFMPEG_PATH", ""))
YTDLP_COOKIES_PATH = (
    _clean_env_val(os.getenv("YTDLP_COOKIES_PATH", ""))
    or _clean_env_val(os.getenv("YOUTUBE_COOKIES_PATH", ""))
)
DEFAULT_VOLUME = _parse_default_volume(os.getenv("MUSIC_DEFAULT_VOLUME", "50"), 0.5)
DEFAULT_247_ENABLED = _parse_bool(os.getenv("MUSIC_247_ENABLED", "false"), False)
YTDLP_FORCE_IPV4 = _parse_bool(os.getenv("YTDLP_FORCE_IPV4", "true"), True)
MAX_QUEUE = _parse_int(os.getenv("MAX_QUEUE_SIZE", "250"), 250, 10, 1000)
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
FOOTER_TEXT = _clean_env_val(os.getenv("FOOTER_TEXT", "Made by Gamer Aditya")) or "Made by Gamer Aditya"
IDLE_DISCONNECT_SECONDS = 120


class SecretRedactingFilter(logging.Filter):
    """Prevents tokens, Spotify secrets, and auth headers from ever appearing in logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            redacted = msg
            for secret in (DISCORD_TOKEN, SPOTIFY_CLIENT_SECRET):
                if secret and len(secret) > 6 and secret in redacted:
                    redacted = redacted.replace(secret, "[REDACTED]")
            if redacted != msg:
                record.msg = redacted
                record.args = ()
        except Exception:
            pass
        return True


def _setup_logging() -> logging.Logger:
    level = getattr(logging, LOG_LEVEL, logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    secret_filter = SecretRedactingFilter()

    handlers: List[logging.Handler] = []
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(fmt)
    stream_handler.addFilter(secret_filter)
    handlers.append(stream_handler)

    try:
        log_dir = Path(__file__).resolve().parent / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_dir / "musicbot.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        file_handler.setFormatter(fmt)
        file_handler.addFilter(secret_filter)
        handlers.append(file_handler)
    except OSError:
        # Container filesystem may restrict writes; stdout logging remains active
        pass

    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    for existing in list(root_logger.handlers):
        root_logger.removeHandler(existing)
    for h in handlers:
        root_logger.addHandler(h)

    # Keep noisy HTTP/discord debug chatter controlled while capturing voice/gateway lifecycle
    logging.getLogger("discord.http").setLevel(logging.WARNING)
    logging.getLogger("discord.gateway").setLevel(logging.INFO)
    logging.getLogger("discord.voice_state").setLevel(logging.INFO)
    logging.getLogger("musicbot.voice").setLevel(logging.INFO)
    return logging.getLogger("musicbot")


logger = _setup_logging()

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


# ==============================================================================
# SYSTEM FFMPEG & OPUS DETECTION (NO STATIC/BUNDLED DOWNLOADS)
# ==============================================================================
_CACHED_FFMPEG: Optional[str] = None


def find_ffmpeg() -> Optional[str]:
    """
    Locates system FFmpeg cleanly without imageio-ffmpeg or static downloads.
    Order: FFMPEG_PATH env -> /usr/bin/ffmpeg (Linux) -> PATH -> standard OS locations.
    """
    global _CACHED_FFMPEG
    if _CACHED_FFMPEG and os.path.isfile(_CACHED_FFMPEG):
        return _CACHED_FFMPEG

    def _is_usable(path: Path) -> bool:
        return path.is_file() and os.access(str(path), os.X_OK if os.name != "nt" else os.F_OK)

    # 1. Explicit env override
    if FFMPEG_PATH_ENV:
        candidate = Path(FFMPEG_PATH_ENV).expanduser()
        if candidate.is_dir():
            candidate = candidate / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
        if _is_usable(candidate):
            _CACHED_FFMPEG = str(candidate)
            return _CACHED_FFMPEG
        logger.warning("Configured FFMPEG_PATH is invalid or not executable: %s", FFMPEG_PATH_ENV)

    # 2. Prefer system /usr/bin/ffmpeg on Linux/Unix VPS & containers
    if os.name != "nt":
        sys_ffmpeg = Path("/usr/bin/ffmpeg")
        if _is_usable(sys_ffmpeg):
            _CACHED_FFMPEG = str(sys_ffmpeg)
            return _CACHED_FFMPEG

    # 3. System PATH
    found = shutil.which("ffmpeg")
    if found:
        _CACHED_FFMPEG = found
        return found

    # 4. Additional Unix/Container paths
    if os.name != "nt":
        unix_paths = [
            Path("/usr/local/bin/ffmpeg"),
            Path("/bin/ffmpeg"),
            Path("/opt/ffmpeg/bin/ffmpeg"),
            Path("/snap/bin/ffmpeg"),
            Path.home() / ".local" / "bin" / "ffmpeg",
            Path.home() / "bin" / "ffmpeg",
        ]
        for p in unix_paths:
            if _is_usable(p):
                _CACHED_FFMPEG = str(p)
                return _CACHED_FFMPEG

    # 5. Windows standard installation paths (for local testing/Windows hosts)
    if os.name == "nt":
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
        for cand in [
            Path("C:/ffmpeg/bin/ffmpeg.exe"),
            Path("C:/Program Files/ffmpeg/bin/ffmpeg.exe"),
            Path("C:/ProgramData/chocolatey/bin/ffmpeg.exe"),
        ]:
            if cand.is_file():
                _CACHED_FFMPEG = str(cand)
                return _CACHED_FFMPEG

    return None


def verify_ffmpeg() -> Tuple[bool, str]:
    """Tests FFmpeg binary by synthesizing 0.1s of 48kHz stereo s16le PCM audio."""
    exe = find_ffmpeg()
    if not exe:
        return False, "FFmpeg executable not found on system."
    try:
        proc = subprocess.run(
            [
                exe,
                "-nostdin",
                "-hide_banner",
                "-loglevel", "error",
                "-f", "lavfi",
                "-i", "sine=frequency=440:duration=0.1",
                "-f", "s16le",
                "-ar", "48000",
                "-ac", "2",
                "pipe:1",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
        )
        if proc.returncode == 0 and len(proc.stdout) > 0:
            return True, exe
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        return False, f"FFmpeg exited with code {proc.returncode}: {err[:200]}"
    except Exception as exc:
        return False, f"FFmpeg verification error: {exc}"


def ensure_opus_loaded() -> bool:
    """
    Ensures libopus is loaded for Discord voice encoding, including minimal
    Ubuntu/Debian/Pterodactyl containers where ctypes.util.find_library fails.
    """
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
                    logger.info("Loaded Opus library: %s", candidate)
                    return True
            except Exception:
                continue

    return discord.opus.is_loaded()


def validate_cookies_path() -> Optional[str]:
    """Returns validated cookies.txt path only when legitimately configured and readable."""
    if not YTDLP_COOKIES_PATH:
        return None
    candidate = Path(YTDLP_COOKIES_PATH).expanduser()
    if candidate.is_file() and os.access(str(candidate), os.R_OK):
        return str(candidate)
    logger.warning("Configured YTDLP_COOKIES_PATH does not exist or is unreadable; ignoring.")
    return None


# ==============================================================================
# UI & EMBED FORMATTERS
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
        return "▬" * length
    fraction = min(1.0, max(0.0, elapsed / total))
    filled = min(length, round(fraction * length))
    return "▬" * filled + "🔘" + "▬" * (length - filled)


def make_embed(
    title: Optional[str] = None,
    description: Optional[str] = None,
    color: discord.Color = discord.Color.blurple(),
) -> discord.Embed:
    embed = discord.Embed(
        title=title,
        description=str(description)[:4096] if description else None,
        color=color,
    )
    embed.set_footer(text=FOOTER_TEXT)
    return embed


def success_embed(text: str) -> discord.Embed:
    return make_embed(description=f"✅ {text}", color=discord.Color.green())


def error_embed(text: str) -> discord.Embed:
    return make_embed(description=f"❌ {text}", color=discord.Color.red())


def info_embed(text: str) -> discord.Embed:
    return make_embed(description=f"ℹ️ {text}", color=discord.Color.blurple())


async def safe_respond(
    interaction: discord.Interaction,
    *,
    embed: Optional[discord.Embed] = None,
    view: Optional[discord.ui.View] = None,
    ephemeral: bool = False,
):
    """Safely replies to an interaction, handling already-deferred or expired states cleanly."""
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
    except discord.NotFound:
        logger.debug("Interaction expired before response could be sent.")
    except discord.HTTPException as exc:
        logger.warning("Failed sending interaction response: %s", exc)


# ==============================================================================
# TRACK MODEL & YT-DLP EXTRACTION
# ==============================================================================
class Track:
    """Encapsulates a playable or queued audio track."""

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
    ):
        self.title: str = title
        self.query: str = query
        self.requester: str = requester
        self.url: str = url
        self.duration: int = duration
        self.author: str = author
        self.thumbnail: str = thumbnail
        self.webpage_url: str = webpage_url or (query if query.startswith("http") else "")
        self.source_provider: str = source_provider


class ExtractionError(Exception):
    """User-facing extraction error with optional hard-failure flag (no retry)."""

    def __init__(self, message: str, permanent: bool = False):
        super().__init__(message)
        self.permanent = permanent


def _build_ydl_opts(extra_opts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    opts: Dict[str, Any] = {
        "format": "bestaudio[ext=webm]/bestaudio[ext=m4a]/bestaudio/best",
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "default_search": "ytsearch",
        "socket_timeout": 15,
        "retries": 2,
        "extractor_retries": 1,
        "restrictfilenames": True,
        "nocheckcertificate": False,
        "buffersize": 1024 * 32,
        "http_chunk_size": 1048576,
    }
    if YTDLP_FORCE_IPV4:
        opts["source_address"] = "0.0.0.0"

    cookies_file = validate_cookies_path()
    if cookies_file:
        opts["cookiefile"] = cookies_file

    if extra_opts:
        opts.update(extra_opts)
    return opts


def classify_ytdlp_error(exc: Exception) -> ExtractionError:
    """Converts raw yt-dlp exceptions into safe, clear, actionable messages."""
    raw = ANSI_ESCAPE_RE.sub("", str(exc)).strip()
    lower = raw.lower()

    if "sign in to confirm your age" in lower or "age-restricted" in lower or "inappropriate for some users" in lower:
        return ExtractionError(
            "This video is age-restricted and requires authorized cookies (`YTDLP_COOKIES_PATH`) to access.",
            permanent=True,
        )
    if "confirm you're not a bot" in lower or "confirm you’re not a bot" in lower or "sign in to confirm" in lower:
        return ExtractionError(
            "YouTube requested account verification for this request. Provide authorized cookies (`YTDLP_COOKIES_PATH`) or try searching by song name.",
            permanent=True,
        )
    if "private video" in lower or "members-only" in lower or "join this channel" in lower:
        return ExtractionError("This video is private or restricted to channel members.", permanent=True)
    if "not available in your country" in lower or "geo-restricted" in lower or "uploader has not made this video available" in lower:
        return ExtractionError("This video is region-restricted and unavailable from the server's location.", permanent=True)
    if "video unavailable" in lower or "this video has been removed" in lower or "account associated with this video has been terminated" in lower:
        return ExtractionError("This video is unavailable or has been removed.", permanent=True)
    if "drm" in lower:
        return ExtractionError("This media source uses DRM protection and cannot be played directly.", permanent=True)
    if "timed out" in lower or "timeout" in lower or "temporary failure in name resolution" in lower:
        return ExtractionError("Connection to the audio provider timed out. Please try again shortly.", permanent=False)
    if "http error 403" in lower or "403: forbidden" in lower:
        return ExtractionError("Audio provider denied access (HTTP 403). Try another source or search query.", permanent=False)

    # Keep error message concise and free of local paths
    clean = raw.splitlines()[-1] if raw else "Failed to extract audio."
    if clean.lower().startswith("error:"):
        clean = clean[6:].strip()
    return ExtractionError(clean[:220] or "Failed to extract audio from source.", permanent=False)


def validate_query_input(query: str):
    """Validates URL schemes and hosts when user passes a link instead of a search term."""
    query = query.strip()
    if not query:
        raise ExtractionError("Please enter a song name or supported URL.", permanent=True)
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", query):
        parsed = urlparse(query)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ExtractionError("Please provide a valid HTTP/HTTPS link or search query.", permanent=True)
        host = parsed.hostname.lower()
        if not any(host == h or host.endswith("." + h) for h in ALLOWED_HOSTS):
            raise ExtractionError(
                "Unsupported link host. Supported sources: YouTube, YouTube Music, SoundCloud, and Spotify.",
                permanent=True,
            )


async def async_extract_info(query: str, extra_opts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Runs yt-dlp extract_info in a worker thread without blocking the event loop."""
    opts = _build_ydl_opts(extra_opts)

    def _call():
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                return ydl.extract_info(query, download=False)
        except yt_dlp.utils.DownloadError as dl_err:
            raise classify_ytdlp_error(dl_err) from None

    loop = asyncio.get_running_loop()
    data = await loop.run_in_executor(None, _call)
    if not data:
        raise ExtractionError("No playable audio streams found for that query.", permanent=True)
    return data


async def resolve_track_stream(track: Track) -> Tuple[str, Dict[str, str], str]:
    """
    Resolves a fresh playable audio stream URL, HTTP headers, and transport protocol
    immediately before starting FFmpeg playback so URLs never expire in long queues.
    """
    query = track.query if track.source_provider == "spotify" else (track.webpage_url or track.query)
    info = await async_extract_info(query)

    if "entries" in info:
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            if track.source_provider == "spotify":
                raise ExtractionError(
                    f"Could not match Spotify track '{track.title}' by '{track.author or 'Unknown'}' to a playable audio source.",
                    permanent=True,
                )
            raise ExtractionError("No playable results found.", permanent=True)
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
    return stream_url, headers, protocol


# ==============================================================================
# SPOTIFY INTEGRATION (CACHED OAUTH TOKEN + EMBED/OEMBED FALLBACK)
# ==============================================================================
class SpotifyResolver:
    """
    Handles legitimate Spotify metadata extraction and playback source matching.
    - Never treats Spotify URLs or 30s previews as full playable streams.
    - Caches OAuth bearer tokens with expiration and refreshes on 401/expiry.
    - Handles invalid Client ID / Client Secret cleanly without exposing credentials.
    - Supports tracks, albums, and paginated playlists via official API + public Embed/oEmbed fallback.
    """

    def __init__(self):
        self._session: Optional[aiohttp.ClientSession] = None
        self._token: Optional[str] = None
        self._expires_at: float = 0.0
        self._token_lock = asyncio.Lock()
        self.last_auth_error: Optional[str] = None

    async def get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=15)
            self._session = aiohttp.ClientSession(timeout=timeout)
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
            auth = aiohttp.BasicAuth(SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET)
            try:
                async with session.post(
                    "https://accounts.spotify.com/api/token",
                    data={"grant_type": "client_credentials"},
                    auth=auth,
                ) as resp:
                    if resp.status in (400, 401):
                        self._token = None
                        self._expires_at = 0.0
                        self.last_auth_error = f"Spotify API authentication rejected (HTTP {resp.status}). Check SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET."
                        logger.warning(self.last_auth_error)
                        return None
                    if resp.status != 200:
                        self.last_auth_error = f"Spotify OAuth endpoint returned HTTP {resp.status}."
                        logger.warning(self.last_auth_error)
                        return None
                    payload = await resp.json()
                    token = payload.get("access_token")
                    expires_in = int(payload.get("expires_in") or 3600)
                    if not token:
                        self.last_auth_error = "Spotify OAuth response missing access_token."
                        return None
                    self._token = token
                    self._expires_at = now + max(60, expires_in - 60)
                    self.last_auth_error = None
                    return self._token
            except aiohttp.ClientError as exc:
                self.last_auth_error = f"Spotify authentication network error: {type(exc).__name__}"
                logger.warning(self.last_auth_error)
                return None

    async def _api_get(self, url: str) -> Tuple[int, Optional[Dict[str, Any]]]:
        token = await self._fetch_token()
        if not token:
            return 401, None

        session = await self.get_session()
        async with session.get(url, headers={"Authorization": f"Bearer {token}"}) as resp:
            if resp.status == 401:
                # Token expired early or revoked; refresh once and retry
                token = await self._fetch_token(force_refresh=True)
                if not token:
                    return 401, None
                async with session.get(url, headers={"Authorization": f"Bearer {token}"}) as retry_resp:
                    data = await retry_resp.json() if retry_resp.status == 200 else None
                    return retry_resp.status, data
            data = await resp.json() if resp.status == 200 else None
            return resp.status, data

    async def _expand_shortlink(self, url: str) -> str:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if host not in ("spotify.link", "spoti.fi"):
            return url
        session = await self.get_session()
        try:
            async with session.get(url, allow_redirects=True) as resp:
                final_url = str(resp.url)
                if "spotify.com" in (urlparse(final_url).hostname or "").lower():
                    return final_url
        except Exception as exc:
            logger.debug("Spotify shortlink expansion failed: %s", exc)
        return url

    @staticmethod
    def _parse_spotify_target(url: str) -> Tuple[str, str]:
        if url.startswith("spotify:"):
            parts = url.split(":")
            if len(parts) >= 3 and parts[1] in ("track", "album", "playlist"):
                return parts[1], parts[2]
        parsed = urlparse(url)
        match = re.search(r"/(track|album|playlist)/([A-Za-z0-9]+)", parsed.path)
        if not match:
            raise ExtractionError(
                "Invalid Spotify URL. Please provide a Spotify track, album, or playlist link.",
                permanent=True,
            )
        return match.groups()

    @staticmethod
    def _clean_text(text: str) -> str:
        return (text or "").replace("\xa0", " ").strip()

    async def resolve(self, url: str, requester: str) -> List[Track]:
        url = await self._expand_shortlink(url)
        kind, item_id = self._parse_spotify_target(url)

        # Strategy 1: Official Spotify Web API (when credentials are configured and valid)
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
                    return [
                        Track(
                            title=title,
                            query=f"ytsearch1:{title} - {artists}" if artists else f"ytsearch1:{title}",
                            requester=requester,
                            author=artists,
                            duration=dur,
                            thumbnail=thumb,
                            webpage_url=web_url,
                            source_provider="spotify",
                        )
                    ]

                # Album or Playlist with pagination up to MAX_QUEUE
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
                    tracks.append(
                        Track(
                            title=title,
                            query=f"ytsearch1:{title} - {artists}" if artists else f"ytsearch1:{title}",
                            requester=requester,
                            author=artists,
                            duration=dur,
                            thumbnail=thumb,
                            webpage_url=web_url,
                            source_provider="spotify",
                        )
                    )
                if tracks:
                    return tracks
                raise ExtractionError(f"This Spotify {kind} contains no playable tracks.", permanent=True)

            if status == 403:
                logger.warning(
                    "Spotify Web API returned HTTP 403 for %s %s (app restricted or editorial playlist); falling back to public Embed/oEmbed.",
                    kind,
                    item_id,
                )
            elif status == 404:
                logger.info("Spotify Web API returned HTTP 404 for %s %s; checking Embed fallback.", kind, item_id)

        # Strategy 2: Public Spotify Embed metadata extraction (works without API keys)
        embed_url = f"https://open.spotify.com/embed/{kind}/{item_id}"
        try:
            session = await self.get_session()
            async with session.get(
                embed_url,
                headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"},
            ) as resp:
                if resp.status == 200:
                    html = await resp.text()
                    match = re.search(r"<script[^>]*id=[\"']__NEXT_DATA__[\"'][^>]*>(.*?)</script>", html)
                    if not match:
                        match = re.search(r"__NEXT_DATA__.*?>(.*?)</script>", html)
                    if match:
                        payload = json.loads(match.group(1))
                        entity = (
                            payload.get("props", {})
                            .get("pageProps", {})
                            .get("state", {})
                            .get("data", {})
                            .get("entity", {})
                        )
                        visual = (entity.get("visualIdentity") or {}).get("image") or []
                        cover_thumb = visual[-1].get("url", "") if visual else ""

                        if kind == "track" and entity.get("name"):
                            title = self._clean_text(entity.get("name"))
                            artists = self._clean_text(
                                ", ".join(a.get("name", "") for a in entity.get("artists", []) if a.get("name"))
                            )
                            dur = int((entity.get("duration") or 0) / 1000)
                            return [
                                Track(
                                    title=title,
                                    query=f"ytsearch1:{title} - {artists}" if artists else f"ytsearch1:{title}",
                                    requester=requester,
                                    author=artists,
                                    duration=dur,
                                    thumbnail=cover_thumb,
                                    webpage_url=url,
                                    source_provider="spotify",
                                )
                            ]

                        track_list = entity.get("trackList") or []
                        tracks = []
                        for item in track_list[:MAX_QUEUE]:
                            title = self._clean_text(item.get("title", ""))
                            artists = self._clean_text(item.get("subtitle", ""))
                            dur = int((item.get("duration") or 0) / 1000)
                            if title:
                                tracks.append(
                                    Track(
                                        title=title,
                                        query=f"ytsearch1:{title} - {artists}" if artists else f"ytsearch1:{title}",
                                        requester=requester,
                                        author=artists,
                                        duration=dur,
                                        thumbnail=cover_thumb,
                                        webpage_url=url,
                                        source_provider="spotify",
                                    )
                                )
                        if tracks:
                            return tracks
        except Exception as exc:
            logger.warning("Spotify Embed metadata fallback failed: %s", exc)

        # Strategy 3: Spotify oEmbed for single tracks
        if kind == "track":
            try:
                session = await self.get_session()
                async with session.get(f"https://open.spotify.com/oembed?url={quote(url)}") as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        title = self._clean_text(data.get("title", ""))
                        if title:
                            return [
                                Track(
                                    title=title,
                                    query=f"ytsearch1:{title}",
                                    requester=requester,
                                    thumbnail=data.get("thumbnail_url", ""),
                                    webpage_url=url,
                                    source_provider="spotify",
                                )
                            ]
            except Exception as exc:
                logger.warning("Spotify oEmbed fallback failed: %s", exc)

        if self.last_auth_error:
            raise ExtractionError(f"{self.last_auth_error} Public fallback also failed for this {kind}.", permanent=True)
        raise ExtractionError(
            f"Could not resolve this Spotify {kind}. Make sure the link is valid and public.",
            permanent=True,
        )


spotify_resolver = SpotifyResolver()


# ==============================================================================
# MULTI-SOURCE INPUT PARSER
# ==============================================================================
async def extract_tracks_from_input(query: str, requester: str) -> List[Track]:
    """Parses Spotify URIs/URLs, YouTube videos/playlists, SoundCloud URLs, or text searches."""
    query = query.strip()

    # Handle spotify:track:... / spotify:playlist:... / spotify:album:... URIs
    if query.startswith("spotify:"):
        return await spotify_resolver.resolve(query, requester)

    validate_query_input(query)
    parsed = urlparse(query)
    host = (parsed.hostname or "").lower()

    # Spotify links
    if "spotify.com" in host or host in ("spotify.link", "spoti.fi"):
        return await spotify_resolver.resolve(query, requester)

    # YouTube playlist handling (avoid breaking on watch?v=...&list=RD... Mix links)
    qs = parse_qs(parsed.query)
    list_id = (qs.get("list") or [""])[0]
    video_id = (qs.get("v") or [""])[0]
    is_yt = ("youtube.com" in host or "youtu.be" in host)
    is_yt_playlist = is_yt and (
        "/playlist" in parsed.path
        or (bool(list_id) and (not video_id or not list_id.startswith("RD")))
    )

    if is_yt_playlist:
        data = await async_extract_info(
            query,
            extra_opts={
                "noplaylist": False,
                "extract_flat": True,
                "playlistend": MAX_QUEUE,
                "skip_download": True,
            },
        )
        entries = [e for e in (data.get("entries") or []) if e]
        if not entries:
            raise ExtractionError("YouTube playlist is empty, private, or unavailable.", permanent=True)

        tracks: List[Track] = []
        for item in entries:
            vid = item.get("id") or ""
            if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                continue
            v_url = f"https://www.youtube.com/watch?v={vid}"
            title = item.get("title") or f"YouTube Video ({vid})"
            if title in ("[Private video]", "[Deleted video]"):
                continue
            author = item.get("artist") or item.get("uploader") or item.get("channel") or ""
            dur = int(item.get("duration") or 0)
            thumb = item.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
            tracks.append(
                Track(
                    title=title,
                    query=v_url,
                    requester=requester,
                    duration=dur,
                    author=author,
                    thumbnail=thumb,
                    webpage_url=v_url,
                    source_provider="youtube",
                )
            )
        if not tracks:
            raise ExtractionError("No public playable videos found in that playlist.", permanent=True)
        return tracks

    # SoundCloud playlists/sets or single YouTube/SoundCloud/Search
    is_url = query.startswith(("http://", "https://"))
    search_query = query if is_url else f"ytsearch1:{query}"
    info = await async_extract_info(
        search_query,
        extra_opts={"noplaylist": False if "soundcloud.com" in host and "/sets/" in parsed.path else True},
    )

    # SoundCloud set or search list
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
                sc_tracks.append(
                    Track(
                        title=item.get("title") or "Unknown Track",
                        query=w_url,
                        requester=requester,
                        url=item.get("url", ""),
                        duration=int(item.get("duration") or 0),
                        author=item.get("artist") or item.get("uploader") or "",
                        thumbnail=item.get("thumbnail") or "",
                        webpage_url=w_url,
                        source_provider="soundcloud",
                    )
                )
            if not sc_tracks:
                raise ExtractionError("No playable tracks found in SoundCloud set.", permanent=True)
            return sc_tracks

    title = info.get("title") or query
    author = info.get("artist") or info.get("uploader") or info.get("channel") or ""
    dur = int(info.get("duration") or 0)
    thumb = info.get("thumbnail") or ""
    webpage = info.get("webpage_url") or (query if is_url else "")
    stream_url = info.get("url", "")
    provider = "soundcloud" if "soundcloud.com" in host else "youtube"

    return [
        Track(
            title=title,
            query=search_query,
            requester=requester,
            url=stream_url,
            duration=dur,
            author=author,
            thumbnail=thumb,
            webpage_url=webpage,
            source_provider=provider,
        )
    ]


# ==============================================================================
# PER-GUILD AUDIO PLAYER (MULTI-SERVER ISOLATION & CLEANUP)
# ==============================================================================
class LoopMode:
    OFF = "off"
    TRACK = "track"
    QUEUE = "queue"


class GuildPlayer:
    """Isolated music player state, queue, and FFmpeg pipeline for a single guild."""

    def __init__(self, bot: commands.Bot, guild: discord.Guild):
        self.bot = bot
        self.guild = guild
        self.queue: deque[Track] = deque()
        self.history: deque[Track] = deque(maxlen=30)
        self.current: Optional[Track] = None
        self.volume: float = DEFAULT_VOLUME
        self.loop_mode: str = LoopMode.OFF
        self.autoplay: bool = False
        self.mode_24_7: bool = DEFAULT_247_ENABLED
        self.filter_name: str = "none"
        self.seek_offset: int = 0

        # Timing tracking
        self.started_at: float = 0.0
        self.paused_at: float = 0.0
        self.paused_total: float = 0.0

        # Concurrency & playback lifecycle
        self.play_lock = asyncio.Lock()
        self.task: Optional[asyncio.Task] = None
        self.idle_task: Optional[asyncio.Task] = None
        self.finished = asyncio.Event()
        self.generation: int = 0
        self._interrupt_reason: Optional[str] = None  # "skip" | "restart" | "stop"
        self.channel: Optional[discord.TextChannel] = None
        self.last_voice_channel_id: Optional[int] = None
        self.panel_message: Optional[discord.Message] = None
        self.panel_lock = asyncio.Lock()
        self._recovering: bool = False

    def elapsed(self) -> int:
        if not self.started_at or not self.current:
            return 0
        end = self.paused_at or time.monotonic()
        raw = end - self.started_at - self.paused_total
        return max(0, int(raw + self.seek_offset))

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
                    logger.info("Idle timeout reached in %s; disconnecting.", self.guild.name)
                    if self.channel:
                        try:
                            await self.channel.send(
                                embed=make_embed(
                                    description="🌙 Left the voice channel after being idle. Use `/247` to keep me connected 24/7."
                                ),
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
        """Connects or recovers voice connection safely with exponential backoff and diagnostics."""
        try:
            voice = await self.bot._voice_manager.ensure_connected(self.guild, target_channel)
            self.last_voice_channel_id = target_channel.id
            return voice
        except VoiceConnectionFailure as err:
            raise ExtractionError(str(err), permanent=err.permanent) from None

    async def pause_worker_preserving_queue(self):
        """Stops active worker without wiping queue or current track progress (used during recovery)."""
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
        """Stops current playback and clears the queue without disconnecting."""
        self.generation += 1
        self._interrupt_reason = "stop"
        self.queue.clear()
        self.seek_offset = 0
        voice = self.guild.voice_client
        if voice and (voice.is_playing() or voice.is_paused()):
            voice.stop()
        await self.update_panel()

    async def shutdown_cleanup(self):
        """Terminates worker tasks and cleans up playback state."""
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
        if seek_offset > 0:
            parts.extend(["-ss", str(seek_offset)])
        return " ".join(parts)

    async def worker(self):
        """Asynchronous per-guild playback loop with full source cleanup and error handling."""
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
                        # Wait briefly in case discord.py is completing an internal 4015/4014 reconnect
                        for _ in range(8):
                            await asyncio.sleep(0.5)
                            voice = self.guild.voice_client
                            if voice and voice.is_connected():
                                break
                    if not voice or not voice.is_connected():
                        logger.warning("Voice client not connected in %s; preserving track and pausing worker.", self.guild.name)
                        if self.current:
                            self.queue.appendleft(self.current)
                            self.current = None
                        break

                    if not ensure_opus_loaded():
                        raise RuntimeError("libopus is not loaded; cannot encode Discord voice audio.")

                    stream_url, headers, protocol = await resolve_track_stream(self.current)
                    if generation != self.generation:
                        self.current = None
                        continue

                    executable = find_ffmpeg()
                    if not executable:
                        raise RuntimeError(
                            "System FFmpeg binary not found. Install ffmpeg (`/usr/bin/ffmpeg`) or set `FFMPEG_PATH` in `.env`."
                        )

                    before_opts = self._build_ffmpeg_before_options(headers, protocol, self.seek_offset)
                    audio_filter = AUDIO_FILTERS.get(self.filter_name, "")
                    ffmpeg_opts = "-vn"
                    if audio_filter:
                        ffmpeg_opts += f' -af "{audio_filter}"'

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
                            logger.error("Discord voice playback callback error in %s: %s", self.guild.name, error)
                        loop.call_soon_threadsafe(self.finished.set)

                    if voice.is_playing() or voice.is_paused():
                        voice.stop()

                    voice.play(source, after=_after_playback)
                    # AudioPlayer now owns `source.cleanup()`, so clear local reference once play starts
                    played_started_ok = True
                    logger.info("Playback started in %s: %s", self.guild.name, self.current.title)

                    await self.update_panel()
                    await self.finished.wait()

                    # Read any FFmpeg stderr warnings/errors for diagnostics
                    ffmpeg_diag = ""
                    if stderr_file:
                        try:
                            stderr_file.seek(0)
                            ffmpeg_diag = stderr_file.read().decode("utf-8", errors="replace").strip()
                        except Exception:
                            pass

                    elapsed_secs = time.monotonic() - self.started_at
                    if playback_errors or (
                        ffmpeg_diag
                        and elapsed_secs < 2.0
                        and self._interrupt_reason is None
                        and (self.current.duration or 0) > 5
                    ):
                        logger.error(
                            "FFmpeg stream issue in %s for '%s': %s",
                            self.guild.name,
                            self.current.title,
                            ffmpeg_diag[-500:] or playback_errors[0],
                        )
                        if self.channel and self._interrupt_reason is None:
                            await self.channel.send(
                                embed=error_embed(
                                    f"Audio stream interrupted for **{discord.utils.escape_markdown(self.current.title)[:100]}**. Moving to next track."
                                ),
                                delete_after=15,
                            )

                    if self._interrupt_reason != "restart":
                        self.seek_offset = 0

                    # Loop handling (accurate for skip, restart, track loop, and queue loop)
                    if self._interrupt_reason is None and generation == self.generation:
                        if self.loop_mode == LoopMode.TRACK:
                            repeat_current = True
                        elif self.loop_mode == LoopMode.QUEUE:
                            self.queue.append(self.current)
                    elif self._interrupt_reason == "skip" and self.loop_mode == LoopMode.QUEUE and generation == self.generation:
                        self.queue.append(self.current)

                    # Autoplay recommendation when queue is exhausted naturally
                    if (
                        not repeat_current
                        and not self.queue
                        and self.autoplay
                        and self.loop_mode == LoopMode.OFF
                        and self._interrupt_reason in (None, "skip")
                        and generation == self.generation
                    ):
                        await self._queue_autoplay_next()

                except Exception as play_err:
                    # Ensure source cleanup if voice.play() never took ownership
                    if source is not None and not locals().get("played_started_ok", False):
                        try:
                            source.cleanup()
                        except Exception:
                            pass

                    logger.exception("Playback error in %s: %s", self.guild.name, play_err)
                    if self.channel:
                        await self.channel.send(
                            embed=error_embed(
                                f"Could not play **{discord.utils.escape_markdown(self.current.title) if self.current else 'track'}**: {str(play_err)[:200]}"
                            ),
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
        finally:
            self.current = None
            self.task = None
            self._interrupt_reason = None
            await self.update_panel()
            if not self.queue and not self.mode_24_7 and not self._recovering:
                self.schedule_idle_disconnect()

    async def _queue_autoplay_next(self):
        if not self.current:
            return
        try:
            search_str = f"{self.current.author} {self.current.title} music"[:180].strip()
            res = await async_extract_info(
                f"ytsearch10:{search_str}",
                extra_opts={"extract_flat": True, "noplaylist": False},
            )
            recent_titles = {t.title.casefold().strip() for t in self.history}
            for item in res.get("entries") or []:
                if not item:
                    continue
                t_title = item.get("title") or ""
                vid = item.get("id") or ""
                if not t_title or not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                    continue
                if t_title.casefold().strip() in recent_titles:
                    continue
                v_url = f"https://www.youtube.com/watch?v={vid}"
                self.queue.append(
                    Track(
                        title=t_title,
                        query=v_url,
                        requester="♾️ Autoplay",
                        duration=int(item.get("duration") or 0),
                        author=item.get("artist") or item.get("uploader") or item.get("channel") or "",
                        thumbnail=item.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                        webpage_url=v_url,
                        source_provider="youtube",
                    )
                )
                if self.channel:
                    await self.channel.send(
                        embed=make_embed(description=f"♾️ **Autoplay Next:** {discord.utils.escape_markdown(t_title)}"),
                        delete_after=15,
                    )
                break
        except Exception as exc:
            logger.warning("Autoplay lookup failed in %s: %s", self.guild.name, exc)

    def build_now_playing_embed(self) -> discord.Embed:
        """Constructs the modern Now Playing / Control Panel embed with all required fields."""
        voice = self.guild.voice_client
        if voice and voice.is_paused():
            status = "⏸️ Paused"
        elif voice and voice.is_playing():
            status = "▶️ Playing"
        else:
            status = "⏹️ Idle"

        if self.current:
            title_escaped = discord.utils.escape_markdown(self.current.title)[:180]
            web_url = self.current.webpage_url or "https://discord.com"
            duration = self.current.duration or 0
            elapsed = self.elapsed()
            dur_label = format_clock(duration) if duration else "LIVE"
            bar = progress_bar(elapsed, duration)
            description = (
                f"🎵 **[{title_escaped}]({web_url})**\n"
                f"**{status}**\n"
                f"⏱️ `{format_clock(elapsed)}` / `{dur_label}`\n"
                f"📊 {bar}"
            )
        else:
            description = f"🎵 **Nothing Playing**\n**{status}**\n⏱️ `00:00` / `00:00`\n📊 {'▬' * 14}"

        embed = make_embed(title="🎧 VECTOR MUSIC PANEL", description=description)

        if self.current and self.current.thumbnail and self.current.thumbnail.startswith("http"):
            embed.set_thumbnail(url=self.current.thumbnail)

        artist_val = (
            discord.utils.escape_markdown(self.current.author)[:60]
            if self.current and self.current.author
            else "Unknown Artist"
        )
        requester_val = (
            discord.utils.escape_markdown(self.current.requester)[:60]
            if self.current
            else "—"
        )
        loop_text = (
            "🔂 Track"
            if self.loop_mode == LoopMode.TRACK
            else "🔁 Queue"
            if self.loop_mode == LoopMode.QUEUE
            else "Off ⚪"
        )
        queue_summary = (
            f"{len(self.queue)} upcoming\nNext: {discord.utils.escape_markdown(self.queue[0].title)[:45]}"
            if self.queue
            else "Empty (0 tracks)"
        )

        embed.add_field(name="👤 Artist / Uploader", value=artist_val, inline=True)
        embed.add_field(name="🎧 Requested by", value=requester_val, inline=True)
        embed.add_field(name="🔊 Current Volume", value=f"{round(self.volume * 100)}%", inline=True)
        embed.add_field(name="📜 Queue Info", value=queue_summary, inline=True)
        embed.add_field(name="🔁 Loop", value=loop_text, inline=True)
        embed.add_field(name="🎛️ Equalizer", value=self.filter_name.title(), inline=True)
        embed.add_field(name="♾️ Autoplay", value="On ✅" if self.autoplay else "Off ⭕", inline=True)
        embed.add_field(name="🌙 24/7 Mode", value="Active 🟢" if self.mode_24_7 else "Off ⚪", inline=True)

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
            except discord.NotFound:
                try:
                    self.panel_message = await self.channel.send(embed=embed, view=view)
                except discord.HTTPException:
                    self.panel_message = None
            except discord.Forbidden:
                logger.warning("Missing permissions to post/edit music panel in #%s", self.channel.name)
            except Exception as exc:
                logger.debug("Panel update exception: %s", exc)


_players: Dict[int, GuildPlayer] = {}


def get_guild_player(bot: commands.Bot, guild: discord.Guild) -> GuildPlayer:
    if guild.id not in _players:
        _players[guild.id] = GuildPlayer(bot, guild)
    return _players[guild.id]


# ==============================================================================
# VOICE VALIDATION & PAGINATION UI
# ==============================================================================
async def require_same_voice(interaction: discord.Interaction) -> Tuple[discord.VoiceClient, GuildPlayer]:
    """Ensures the caller is in the same voice channel as the bot."""
    if not interaction.guild:
        raise ExtractionError("This command can only be used inside a Discord server.", permanent=True)
    voice = interaction.guild.voice_client
    user_voice = interaction.user.voice.channel if interaction.user.voice else None
    if not voice or not voice.is_connected() or not voice.channel:
        raise ExtractionError("I am not currently connected to any voice channel.", permanent=True)
    if not user_voice or user_voice.id != voice.channel.id:
        raise ExtractionError(f"Join **{voice.channel.name}** first to control playback.", permanent=True)
    return voice, get_guild_player(interaction.client, interaction.guild)


class QueuePaginatorView(discord.ui.View):
    """Interactive pagination view for long music queues."""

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
            await safe_respond(interaction, embed=error_embed("Only the user who ran `/queue` can flip pages."), ephemeral=True)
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


# ==============================================================================
# INTERACTIVE CONTROL PANEL (MODALS, BUTTONS, EQUALIZER)
# ==============================================================================
class SearchModal(discord.ui.Modal, title="Search & Play Music"):
    query_input = discord.ui.TextInput(
        label="Song Title, Artist, or URL",
        placeholder="e.g. Never Gonna Give You Up, YouTube, Spotify, or SoundCloud link",
        min_length=1,
        max_length=400,
        required=True,
    )

    def __init__(self, bot: commands.Bot):
        super().__init__()
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True, ephemeral=False)
        try:
            if not interaction.guild or not interaction.user.voice or not interaction.user.voice.channel:
                await safe_respond(interaction, embed=error_embed("Join a voice channel first to play music."))
                return

            channel = interaction.user.voice.channel
            player = get_guild_player(self.bot, interaction.guild)

            async with player.play_lock:
                await player.ensure_voice_connected(channel)
                tracks = await extract_tracks_from_input(self.query_input.value, interaction.user.display_name)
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
                embed = make_embed(
                    title="🎶 Added to Queue",
                    description=f"**[{discord.utils.escape_markdown(first.title)}]({first.webpage_url or 'https://discord.com'})**",
                )
                if first.author:
                    embed.add_field(name="👤 Artist", value=discord.utils.escape_markdown(first.author)[:50], inline=True)
                embed.add_field(name="📜 Position", value="Playing now ▶️" if starts_now else f"#{pos} in queue", inline=True)
                if len(queued) > 1:
                    embed.add_field(name="➕ Added", value=f"{len(queued)} tracks", inline=True)
                if first.thumbnail and first.thumbnail.startswith("http"):
                    embed.set_thumbnail(url=first.thumbnail)

                await safe_respond(interaction, embed=embed)
                await player.update_panel(move_to_bottom=True)
                player.start()
        except Exception as exc:
            logger.exception("Modal search error: %s", exc)
            await safe_respond(interaction, embed=error_embed(f"Search failed: {str(exc)[:200]}"))


class FilterSelect(discord.ui.Select):
    """Audio Equalizer Dropdown Selector."""

    def __init__(self):
        options = [
            discord.SelectOption(label="Normal (Reset)", value="none", emoji="🎧", description="Clear all DSP audio filters"),
            discord.SelectOption(label="Bass Boost", value="bassboost", emoji="🔊", description="Enhanced punchy sub-bass frequencies"),
            discord.SelectOption(label="Nightcore", value="nightcore", emoji="⚡", description="High pitch & 1.25x tempo boost"),
            discord.SelectOption(label="Slowed", value="slow", emoji="🌙", description="0.85x down-tempo relaxed speed"),
            discord.SelectOption(label="Vaporwave", value="vaporwave", emoji="🌊", description="Retro 0.8x pitched nostalgia"),
            discord.SelectOption(label="8D Surround Audio", value="8d", emoji="🔄", description="Binaural dynamic left/right pulsator"),
            discord.SelectOption(label="Karaoke", value="karaoke", emoji="🎤", description="Center vocal suppression filter"),
            discord.SelectOption(label="Treble Boost", value="treble", emoji="✨", description="Brighten high-end audio presence"),
            discord.SelectOption(label="Soft Filter", value="soft", emoji="☁️", description="Warm lowpass filter under 5000Hz"),
        ]
        super().__init__(
            placeholder="🎛️ Select Audio Equalizer / DSP Effect...",
            custom_id="music:filter_select",
            min_values=1,
            max_values=1,
            options=options,
            row=2,
        )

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
            msg = f"🎛️ Default filter set to **{choice.title()}**."

        await safe_respond(interaction, embed=success_embed(msg))
        await player.update_panel()


class MusicControlView(discord.ui.View):
    """Persistent Control Panel with playback controls, search modal, and DSP equalizer."""

    def __init__(self, bot: commands.Bot, player: Optional[GuildPlayer] = None):
        super().__init__(timeout=None)
        self.bot = bot
        self.add_item(FilterSelect())

        if player is not None:
            has_current = player.current is not None
            self.toggle.disabled = not has_current
            self.skip.disabled = not has_current
            self.stop.disabled = (not has_current and not player.queue)
            can_prev = (len(player.history) >= 2) or (not has_current and len(player.history) >= 1)
            self.previous.disabled = not can_prev
            self.shuffle.disabled = (len(player.queue) < 2)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        try:
            await require_same_voice(interaction)
            return True
        except ExtractionError as err:
            await safe_respond(interaction, embed=error_embed(str(err)), ephemeral=True)
            return False

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item):
        logger.exception("MusicControlView interaction error: %s", error)
        await safe_respond(interaction, embed=error_embed("Interaction failed or expired. Run `/panel` to refresh controls."), ephemeral=True)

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
            await safe_respond(interaction, embed=error_embed("Nothing is currently playing to skip."))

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
        lines = [
            f"`#{i}` **[{discord.utils.escape_markdown(t.title[:55])}]({t.webpage_url or 'https://discord.com'})** ({format_clock(t.duration)})"
            for i, t in enumerate(player.queue, 1)
        ]
        embed = make_embed(
            title=f"📜 Server Queue ({len(player.queue)} songs)",
            description="\n".join(lines[:12]),
        )
        if len(player.queue) > 12:
            embed.set_footer(text=f"Showing top 12 of {len(player.queue)} songs • Use /queue for full pagination")
        await safe_respond(interaction, embed=embed)


# ==============================================================================
# BOT CLASS, LIFECYCLE, INTENTS & VOICE STATE HANDLING
# ==============================================================================
intents = discord.Intents.default()
intents.guilds = True
intents.voice_states = True
intents.message_content = False  # Privileged intent not needed for slash commands


class MusicBot(commands.Bot):
    def __init__(self):
        super().__init__(
            command_prefix=COMMAND_PREFIX,
            intents=intents,
            help_command=None,
        )
        self._views_registered = False
        self._commands_synced = False
        self._startup_ready_logged = False
        self._voice_manager = VoiceConnectionManager(self, ensure_opus_loaded)
        self._bg_diag_started = False

    async def setup_hook(self):
        if not self._views_registered:
            self.add_view(MusicControlView(self))
            self._views_registered = True
            logger.info("Registered persistent MusicControlView.")

    async def on_disconnect(self):
        logger.warning("Discord Gateway disconnected; awaiting automatic resume/reconnect.")

    async def on_resumed(self):
        logger.info("Discord Gateway session resumed cleanly.")

    async def on_ready(self):
        if not self._startup_ready_logged:
            print_status("SUCCESS", "Music Bot is ready!")
            self._startup_ready_logged = True

        logger.info("=" * 60)
        logger.info("Authenticated as: %s (ID: %s)", self.user.name, self.user.id)
        logger.info("Connected to %d servers.", len(self.guilds))
        logger.info("Opus loaded: %s | FFmpeg: %s", ensure_opus_loaded(), find_ffmpeg() or "NOT FOUND")
        logger.info("=" * 60)

        activity = discord.Activity(
            type=discord.ActivityType.listening,
            name="🔊/play | 🎶/playlist",
        )
        await self.change_presence(status=discord.Status.online, activity=activity)

        if not self._commands_synced:
            try:
                synced = await self.tree.sync()
                self._commands_synced = True
                logger.info("Synchronized %d application slash commands.", len(synced))
            except Exception as exc:
                logger.exception("Failed syncing slash commands: %s", exc)

        if not panel_update_task.is_running():
            panel_update_task.start()

        if not self._bg_diag_started:
            self._bg_diag_started = True
            asyncio.create_task(self._log_startup_network_diagnostics(), name="startup-network-diag")

    async def _log_startup_network_diagnostics(self):
        try:
            report = await run_full_diagnostics(
                deep_network_check=True,
                mask_private_ips=True,
                find_ffmpeg_fn=find_ffmpeg,
                verify_ffmpeg_fn=verify_ffmpeg,
                ensure_opus_fn=ensure_opus_loaded,
            )
            env = report.environment
            net = report.network
            logger.info(
                "Startup Environment: OS=%s | Virt=%s | Container=%s | Arch=%s | Python=%s",
                env.os_name,
                env.virtualization,
                env.container_runtime,
                env.architecture,
                env.python_version,
            )
            logger.info(
                "Startup Network: DNS=%s | TCP443=%s | UDP_Socket=%s | UDP_STUN=%s | Restriction=%s",
                net.dns_check.status if net.dns_check else "N/A",
                net.tcp_gateway_check.status if net.tcp_gateway_check else "N/A",
                net.udp_socket_check.status if net.udp_socket_check else "N/A",
                net.udp_stun_roundtrip_check.status if net.udp_stun_roundtrip_check else "N/A",
                net.upstream_udp_restriction,
            )
            if report.overall_status == STATUS_FAIL:
                for item in report.advice:
                    if item.severity == STATUS_FAIL:
                        logger.warning("Diagnostic Alert [%s]: %s -> %s", item.scope, item.issue, item.solution)
        except Exception as exc:
            logger.debug("Startup network diagnostic probe failed: %s", exc)

    async def close(self):
        logger.info("Shutting down bot cleanly...")
        if panel_update_task.is_running():
            panel_update_task.cancel()

        for guild_id in list(_players.keys()):
            self._voice_manager.mark_intentional_disconnect(guild_id)

        for player in list(_players.values()):
            await player.shutdown_cleanup()

        for voice_client in list(self.voice_clients):
            try:
                await voice_client.disconnect(force=True)
            except Exception:
                pass

        await spotify_resolver.close()
        await super().close()


bot = MusicBot()


@tasks.loop(seconds=12)
async def panel_update_task():
    for player in list(_players.values()):
        if player.current and player.panel_message:
            try:
                await player.update_panel()
            except discord.HTTPException:
                pass


@panel_update_task.before_loop
async def before_panel_update():
    await bot.wait_until_ready()


@bot.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    """Handles bot disconnects/moves, unexpected drop recovery with queue preservation, and empty-channel auto-leave."""
    if not member.guild:
        return

    player = get_guild_player(bot, member.guild)

    # Bot's own voice state changed
    if bot.user and member.id == bot.user.id:
        if before.channel and not after.channel:
            if bot._voice_manager.consume_intentional_disconnect(member.guild.id):
                logger.info("Bot intentionally disconnected from voice in %s.", member.guild.name)
                await player.shutdown_cleanup()
                await player.update_panel()
                return

            has_pending = bool(player.current or player.queue or player.mode_24_7)
            if not has_pending:
                logger.info("Bot disconnected from idle voice in %s; cleaning up.", member.guild.name)
                await player.shutdown_cleanup()
                await player.update_panel()
                return

            logger.warning(
                "Unexpected voice disconnect in %s (from #%s); preserving %d queued track(s) and attempting recovery.",
                member.guild.name,
                before.channel.name,
                len(player.queue) + (1 if player.current else 0),
            )
            player._recovering = True
            await player.pause_worker_preserving_queue()
            target_ch_id = before.channel.id

            def _should_recover() -> bool:
                ch = member.guild.get_channel(target_ch_id)
                if not ch:
                    return False
                if player.mode_24_7:
                    return True
                humans_in_ch = [m for m in ch.members if not m.bot]
                return len(humans_in_ch) > 0 and bool(player.queue or player.current)

            async def _on_recovered(vc: discord.VoiceClient):
                player._recovering = False
                player.last_voice_channel_id = vc.channel.id if vc.channel else target_ch_id
                if player.queue:
                    player.start()
                await player.update_panel()
                if player.channel:
                    try:
                        await player.channel.send(
                            embed=info_embed("🔄 Voice connection restored! Resuming queue automatically."),
                            delete_after=15,
                        )
                    except discord.HTTPException:
                        pass

            async def _on_give_up(reason: str):
                player._recovering = False
                logger.warning("Voice recovery stopped in %s: %s", member.guild.name, reason)
                await player.shutdown_cleanup()
                await player.update_panel()
                if player.channel:
                    try:
                        await player.channel.send(
                            embed=error_embed(f"Voice connection lost ({reason})."),
                            delete_after=20,
                        )
                    except discord.HTTPException:
                        pass

            bot._voice_manager.schedule_recovery(
                member.guild,
                target_ch_id,
                on_reconnected=_on_recovered,
                on_give_up=_on_give_up,
                check_should_recover=_should_recover,
            )
        elif before.channel and after.channel and before.channel.id != after.channel.id:
            player.last_voice_channel_id = after.channel.id
            logger.info("Bot moved from %s to %s in %s.", before.channel.name, after.channel.name, member.guild.name)
        return

    voice = member.guild.voice_client
    if not voice or not voice.channel:
        return

    if player.mode_24_7:
        return

    humans = [m for m in voice.channel.members if not m.bot]
    if len(humans) == 0:
        logger.info("All listeners left %s in %s; disconnecting.", voice.channel.name, member.guild.name)
        if player.channel:
            try:
                await player.channel.send(
                    embed=make_embed(
                        description="👋 Everyone left the voice channel. Disconnected to save server resources. (Use `/247` to enable 24/7 mode)."
                    ),
                    delete_after=15,
                )
            except discord.HTTPException:
                pass
        await player.shutdown_cleanup()
        await bot._voice_manager.disconnect_clean(member.guild)
        await player.update_panel()


# ==============================================================================
# SLASH COMMANDS (PROFESSIONAL DESCRIPTIONS, EMOJIS & VALIDATION)
# ==============================================================================
@bot.tree.command(name="play", description="🎵 Play your favourite song or search for music")
@app_commands.describe(query="Song name, artist, YouTube URL/playlist, Spotify track/album/playlist, or SoundCloud link")
@app_commands.guild_only()
async def play_slash(interaction: discord.Interaction, query: str):
    await interaction.response.defer(thinking=True, ephemeral=False)
    try:
        if not interaction.user.voice or not interaction.user.voice.channel:
            await safe_respond(interaction, embed=error_embed("You must join a voice channel first to play music!"))
            return

        channel = interaction.user.voice.channel
        player = get_guild_player(bot, interaction.guild)

        async with player.play_lock:
            await player.ensure_voice_connected(channel)
            tracks = await extract_tracks_from_input(query, interaction.user.display_name)
            available = MAX_QUEUE - len(player.queue) - (1 if player.current else 0)
            if available <= 0:
                await safe_respond(interaction, embed=error_embed(f"Queue is full! Maximum limit is {MAX_QUEUE} songs."))
                return

            queued = tracks[:available]
            player.channel = interaction.channel
            starts_now = (player.current is None and not player.queue)
            pos = len(player.queue) + 1
            player.queue.extend(queued)

            first = queued[0]
            embed = make_embed(
                title="🎶 Added to Queue",
                description=f"**[{discord.utils.escape_markdown(first.title)}]({first.webpage_url or 'https://discord.com'})**",
            )
            if first.author:
                embed.add_field(name="👤 Artist / Uploader", value=discord.utils.escape_markdown(first.author)[:50], inline=True)
            if first.duration:
                embed.add_field(name="⏱️ Duration", value=format_clock(first.duration), inline=True)
            embed.add_field(name="📜 Status", value="Playing now ▶️" if starts_now else f"Position #{pos}", inline=True)
            if len(queued) > 1:
                embed.add_field(name="➕ Playlist Added", value=f"{len(queued)} tracks queued", inline=True)
            if first.thumbnail and first.thumbnail.startswith("http"):
                embed.set_thumbnail(url=first.thumbnail)

            await safe_respond(interaction, embed=embed)
            await player.update_panel(move_to_bottom=True)
            player.start()
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)))
    except Exception as exc:
        logger.exception("Play command exception: %s", exc)
        await safe_respond(interaction, embed=error_embed(f"Could not load audio: {str(exc)[:200]}"))


@bot.tree.command(name="join", description="🔊 Connect the music bot to your current voice channel")
@app_commands.guild_only()
async def join_slash(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True, ephemeral=False)
    try:
        if not interaction.user.voice or not interaction.user.voice.channel:
            await safe_respond(interaction, embed=error_embed("You must join a voice channel first."))
            return
        player = get_guild_player(bot, interaction.guild)
        async with player.play_lock:
            voice = await player.ensure_voice_connected(interaction.user.voice.channel)
            player.channel = interaction.channel
        await safe_respond(interaction, embed=success_embed(f"Connected to **{voice.channel.name}**!"))
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)))
    except Exception as exc:
        logger.exception("Join command error: %s", exc)
        await safe_respond(interaction, embed=error_embed(f"Failed to join voice channel: {str(exc)[:180]}"))


@bot.tree.command(name="pause", description="⏸️ Pause the currently playing song")
@app_commands.guild_only()
async def pause_slash(interaction: discord.Interaction):
    try:
        voice, player = await require_same_voice(interaction)
        if not voice.is_playing():
            await safe_respond(interaction, embed=error_embed("Nothing is currently playing to pause."))
            return
        voice.pause()
        player.mark_pause()
        await safe_respond(interaction, embed=success_embed("Playback paused ⏸️"))
        await player.update_panel()
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="resume", description="▶️ Resume your favourite music")
@app_commands.guild_only()
async def resume_slash(interaction: discord.Interaction):
    try:
        voice, player = await require_same_voice(interaction)
        if not voice.is_paused():
            await safe_respond(interaction, embed=error_embed("Playback is not currently paused."))
            return
        voice.resume()
        player.mark_resume()
        await safe_respond(interaction, embed=success_embed("Playback resumed ▶️"))
        await player.update_panel()
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="skip", description="⏭️ Skip the current track")
@app_commands.guild_only()
async def skip_slash(interaction: discord.Interaction):
    try:
        voice, player = await require_same_voice(interaction)
        if not voice.is_playing() and not voice.is_paused():
            await safe_respond(interaction, embed=error_embed("Nothing is currently playing to skip."))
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
            await safe_respond(interaction, embed=error_embed("No previous track found in history."))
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


@bot.tree.command(name="disconnect", description="👋 Disconnect the music bot from voice chat")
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


@bot.tree.command(name="nowplaying", description="🎧 See what's currently playing")
@app_commands.guild_only()
async def nowplaying_slash(interaction: discord.Interaction):
    player = get_guild_player(bot, interaction.guild)
    if not player.current:
        await safe_respond(interaction, embed=info_embed("Nothing is currently playing."))
        return
    embed = player.build_now_playing_embed()
    view = MusicControlView(bot, player=player)
    await safe_respond(interaction, embed=embed, view=view)


@bot.tree.command(name="queue", description="📜 View all upcoming songs in the queue")
@app_commands.guild_only()
async def queue_slash(interaction: discord.Interaction):
    player = get_guild_player(bot, interaction.guild)
    if not player.queue:
        current_info = (
            f"\n\n**Currently Playing:** [{discord.utils.escape_markdown(player.current.title)}]({player.current.webpage_url or 'https://discord.com'})"
            if player.current
            else ""
        )
        await safe_respond(
            interaction,
            embed=make_embed(title="📜 Server Music Queue", description=f"The queue is empty.{current_info}"),
        )
        return

    per_page = 10
    queue_list = list(player.queue)
    pages: List[discord.Embed] = []
    for start in range(0, len(queue_list), per_page):
        chunk = queue_list[start:start + per_page]
        lines = [
            f"`#{idx}` **[{discord.utils.escape_markdown(t.title[:55])}]({t.webpage_url or 'https://discord.com'})** | `{format_clock(t.duration)}` (by {discord.utils.escape_markdown(t.requester)})"
            for idx, t in enumerate(chunk, start=start + 1)
        ]
        embed = make_embed(
            title=f"📜 Music Queue ({len(queue_list)} songs)",
            description="\n".join(lines),
        )
        if player.current:
            embed.add_field(
                name="🎧 Now Playing",
                value=f"{discord.utils.escape_markdown(player.current.title)[:100]} (`{format_clock(player.elapsed())}` / `{format_clock(player.current.duration)}`)",
                inline=False,
            )
        pages.append(embed)

    if len(pages) == 1:
        await safe_respond(interaction, embed=pages[0])
    else:
        view = QueuePaginatorView(pages, author_id=interaction.user.id)
        await safe_respond(interaction, embed=pages[0], view=view)


@bot.tree.command(name="volume", description="🔊 Adjust the music volume")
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
@app_commands.describe(timestamp="Target timestamp in seconds or mm:ss (e.g. 1:30 or 90)")
@app_commands.guild_only()
async def seek_slash(interaction: discord.Interaction, timestamp: str):
    try:
        voice, player = await require_same_voice(interaction)
        if not player.current:
            await safe_respond(interaction, embed=error_embed("Nothing is currently playing to seek."))
            return

        seconds = 0
        try:
            if ":" in timestamp:
                parts = timestamp.strip().split(":")
                if len(parts) == 2:
                    seconds = int(parts[0]) * 60 + int(parts[1])
                elif len(parts) == 3:
                    seconds = int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
                else:
                    raise ValueError
            else:
                seconds = int(timestamp.strip())
        except ValueError:
            await safe_respond(interaction, embed=error_embed("Invalid timestamp format. Use `mm:ss` or seconds (e.g. `1:30` or `90`)."))
            return

        if seconds < 0 or (player.current.duration and seconds > player.current.duration):
            await safe_respond(
                interaction,
                embed=error_embed(f"Timestamp out of bounds (Track length: `{format_clock(player.current.duration)}`)."),
            )
            return

        player._interrupt_reason = "restart"
        player.seek_offset = seconds
        player.queue.appendleft(player.current)
        if voice.is_playing() or voice.is_paused():
            voice.stop()
        await safe_respond(interaction, embed=success_embed(f"Seeked to `{format_clock(seconds)}` ⏩"))
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="loop", description="🔁 Enable or disable song and queue looping")
@app_commands.describe(mode="Choose repeating single track, entire queue, or disable")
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


@bot.tree.command(name="shuffle", description="🔀 Shuffle your music queue")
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
        await safe_respond(interaction, embed=success_embed(f"Shuffled **{len(items)}** tracks in queue 🔀"))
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
        await safe_respond(interaction, embed=success_embed(f"Cleared **{count}** upcoming songs from queue 🧹"))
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
@app_commands.describe(position="Queue number of the song to remove")
@app_commands.autocomplete(position=_remove_position_autocomplete)
@app_commands.guild_only()
async def remove_slash(interaction: discord.Interaction, position: int):
    try:
        _, player = await require_same_voice(interaction)
        if position < 1 or position > len(player.queue):
            await safe_respond(interaction, embed=error_embed(f"Invalid position. Enter a number between 1 and {len(player.queue)}."))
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


@bot.tree.command(name="filter", description="🎛️ Apply FFmpeg audio equalizer filters (Bass Boost, Nightcore, 8D, etc.)")
@app_commands.describe(name="Select an audio effect")
@app_commands.choices(name=[
    app_commands.Choice(name="None (Reset Normal)", value="none"),
    app_commands.Choice(name="Bass Boost", value="bassboost"),
    app_commands.Choice(name="Nightcore (Fast + High Pitch)", value="nightcore"),
    app_commands.Choice(name="Slowed (Downtempo)", value="slow"),
    app_commands.Choice(name="Vaporwave", value="vaporwave"),
    app_commands.Choice(name="8D Audio (Surround Pulsator)", value="8d"),
    app_commands.Choice(name="Karaoke (Vocal Suppression)", value="karaoke"),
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
            msg = f"Default filter set to **{name.name}**."
        await safe_respond(interaction, embed=success_embed(msg))
        await player.update_panel()
    except ExtractionError as exc:
        await safe_respond(interaction, embed=error_embed(str(exc)), ephemeral=True)


@bot.tree.command(name="panel", description="🎛️ Post or refresh the interactive Music Control Panel")
@app_commands.guild_only()
async def panel_slash(interaction: discord.Interaction):
    player = get_guild_player(bot, interaction.guild)
    player.channel = interaction.channel
    await player.update_panel(move_to_bottom=True)
    await safe_respond(interaction, embed=success_embed("Interactive Music Control Panel posted below!"))


@bot.tree.command(name="247", description="🌙 Enable or disable 24/7 voice-channel mode")
@app_commands.guild_only()
async def mode_247_slash(interaction: discord.Interaction):
    player = get_guild_player(bot, interaction.guild)
    player.mode_24_7 = not player.mode_24_7
    if player.mode_24_7:
        player.cancel_idle_timer()
        status = "Enabled 🌙 (Bot will stay connected 24/7)"
    else:
        status = "Disabled ⚪ (Bot will auto-leave when idle)"
        if not player.current and not player.queue:
            player.schedule_idle_disconnect()
    await safe_respond(interaction, embed=success_embed(f"24/7 Mode: **{status}**"))
    await player.update_panel()


@bot.tree.command(name="autoplay", description="♾️ Toggle smart autoplay recommendations when queue finishes")
@app_commands.guild_only()
async def autoplay_slash(interaction: discord.Interaction):
    player = get_guild_player(bot, interaction.guild)
    player.autoplay = not player.autoplay
    status = "Enabled ✅ (Smart recommendations active)" if player.autoplay else "Disabled ⭕"
    await safe_respond(interaction, embed=success_embed(f"Autoplay: **{status}**"))
    await player.update_panel()


@bot.tree.command(name="lyrics", description="📝 Find lyrics for the currently playing song")
@app_commands.describe(query="Song title and artist (defaults to currently playing song)")
@app_commands.guild_only()
async def lyrics_slash(interaction: discord.Interaction, query: Optional[str] = None):
    await interaction.response.defer(thinking=True, ephemeral=False)
    player = get_guild_player(bot, interaction.guild)
    target = query.strip() if query else (player.current.title if player.current else "")
    if not target:
        await safe_respond(interaction, embed=error_embed("No song is currently playing. Provide a song title: `/lyrics query:Song Name`."))
        return

    try:
        session = await spotify_resolver.get_session()
        url = f"https://lrclib.net/api/search?q={quote(target[:150])}"
        async with session.get(url, headers={"User-Agent": "VectorMusicBot/2.1"}) as resp:
            if resp.status == 200:
                data = await resp.json()
                match = next((item for item in data if item.get("plainLyrics")), None)
                if match and match.get("plainLyrics"):
                    text = match["plainLyrics"]
                    if len(text) > 3900:
                        text = text[:3850] + "\n... [Lyrics Truncated]"
                    embed = make_embed(
                        title=f"📝 Lyrics: {match.get('trackName', target)} - {match.get('artistName', '')}",
                        description=text,
                    )
                    embed.set_footer(text=f"Lyrics provided via LRCLIB • {FOOTER_TEXT}")
                    await safe_respond(interaction, embed=embed)
                    return
        await safe_respond(interaction, embed=error_embed(f"No lyrics found for **{discord.utils.escape_markdown(target)}**."))
    except Exception as exc:
        logger.warning("Lyrics lookup error: %s", exc)
        await safe_respond(interaction, embed=error_embed("Lyrics service is temporarily unreachable."))


@bot.tree.command(name="ping", description="🏓 Check Gateway WebSocket latency and host uptime")
async def ping_slash(interaction: discord.Interaction):
    latency = round(bot.latency * 1000)
    embed = make_embed(
        title="🏓 Gateway Latency",
        description=f"**WebSocket Ping:** `{latency} ms`\n**Runtime Host:** `{platform.system()} {platform.machine()}`",
    )
    await safe_respond(interaction, embed=embed)


@bot.tree.command(name="status", description="📊 Inspect FFmpeg, Opus, Spotify, and active audio streams")
@app_commands.guild_only()
async def status_slash(interaction: discord.Interaction):
    ffmpeg_ok, ffmpeg_info = verify_ffmpeg()
    opus_ok = ensure_opus_loaded()
    total_players = len(_players)
    active = sum(1 for p in _players.values() if p.current is not None)
    player = get_guild_player(bot, interaction.guild)

    embed = make_embed(
        title="📊 System Diagnostics & Audio Status",
        description="Voice Engine & VPS Compatibility Check",
    )
    embed.add_field(name="Python Runtime", value=f"{sys.version.split()[0]} on {platform.system()} {platform.machine()}", inline=False)
    embed.add_field(name="FFmpeg Engine", value=f"Verified ✅ (`{ffmpeg_info}`)" if ffmpeg_ok else f"Failed ❌ ({ffmpeg_info})", inline=False)
    embed.add_field(name="Opus Encoder", value="Loaded ✅" if opus_ok else "Not Loaded ❌", inline=True)
    embed.add_field(name="Gateway Latency", value=f"{round(bot.latency * 1000)} ms", inline=True)
    embed.add_field(name="Global Streams", value=f"{active} active / {total_players} guilds", inline=True)
    embed.add_field(name="Guild Voice", value="Connected 🟢" if interaction.guild.voice_client else "Idle ⚪", inline=True)
    embed.add_field(name="Guild Queue", value=f"{len(player.queue)} tracks", inline=True)
    embed.add_field(name="24/7 Mode", value="Enabled 🌙" if player.mode_24_7 else "Off ⚪", inline=True)
    await safe_respond(interaction, embed=embed)


def _diag_badge(status: str) -> str:
    if status == STATUS_PASS:
        return "✅ PASS"
    if status == STATUS_WARN:
        return "⚠️ WARNING"
    return "❌ FAIL"


async def _is_diag_authorized(interaction: discord.Interaction) -> bool:
    if await bot.is_owner(interaction.user):
        return True
    if interaction.guild and isinstance(interaction.user, discord.Member):
        return bool(interaction.user.guild_permissions.administrator)
    return False


@bot.tree.command(name="musicdiagnostics", description="🩺 Admin/Owner diagnostics for voice networking, UDP, and audio stack")
@app_commands.describe(
    deep_check="Run live DNS, TCP 443, IPv4/IPv6, and bidirectional UDP/STUN probes (recommended)",
    attach_report="Attach a sanitized diagnostic report text file (no secrets/tokens)",
)
@app_commands.default_permissions(administrator=True)
async def musicdiagnostics_slash(
    interaction: discord.Interaction,
    deep_check: bool = True,
    attach_report: bool = False,
):
    if not await _is_diag_authorized(interaction):
        await safe_respond(
            interaction,
            embed=error_embed("Only the Bot Owner or Server Administrators can run `/musicdiagnostics`."),
            ephemeral=True,
        )
        return

    await interaction.response.defer(thinking=True, ephemeral=True)

    guild = interaction.guild
    player = get_guild_player(bot, guild) if guild else None
    telemetry = bot._voice_manager.get_telemetry(guild.id) if guild else None
    voice = guild.voice_client if guild else None
    last_err = (telemetry.last_error if telemetry and telemetry.last_error else bot._voice_manager.last_global_error) or None

    voice_status = "Disconnected"
    if voice and voice.is_connected():
        ws_lat = f"{round(voice.latency * 1000)} ms" if voice.latency != float("inf") else "N/A"
        voice_status = f"Connected (`{voice.channel.name if voice.channel else 'unknown'}` | WS {ws_lat})"
    elif telemetry and telemetry.stage != "idle":
        voice_status = f"Idle/Recovering (stage: `{telemetry.stage}`)"

    discord_info = {
        "Gateway": f"Connected (`{round(bot.latency * 1000)} ms`)" if not bot.is_closed() else "Closed",
        "Voice Connection": voice_status,
        "discord.py": f"v{discord.__version__}",
        "Encryption / DAVE": (
            f"`{telemetry.encryption_mode or 'N/A'}` / DAVE v{telemetry.dave_protocol_version}"
            if telemetry
            else "N/A"
        ),
        "Last Voice Error": (
            f"`{telemetry.last_error_stage}` (code `{telemetry.last_close_code}`): {telemetry.last_error[:140]}"
            if telemetry and telemetry.last_error
            else (last_err[:160] if last_err else "None")
        ),
    }

    spotify_state = (
        "OAuth Configured"
        if (SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET)
        else "Public Embed/oEmbed Fallback"
    )
    music_info = {
        "Audio Sources": f"YouTube / SoundCloud / Spotify ({spotify_state})",
        "Player State": (
            f"{'Playing' if (voice and voice.is_playing()) else 'Paused' if (voice and voice.is_paused()) else 'Idle'} | "
            f"Queue: {len(player.queue)} | 24/7: {'On' if player.mode_24_7 else 'Off'}"
            if player
            else "DM Scope"
        ),
    }

    report = await run_full_diagnostics(
        deep_network_check=deep_check,
        mask_private_ips=True,
        find_ffmpeg_fn=find_ffmpeg,
        verify_ffmpeg_fn=verify_ffmpeg,
        ensure_opus_fn=ensure_opus_loaded,
        discord_info=discord_info,
        music_info=music_info,
        last_voice_error=last_err,
    )

    env = report.environment
    net = report.network
    deps = report.dependencies

    color = (
        discord.Color.green()
        if report.overall_status == STATUS_PASS
        else discord.Color.gold()
        if report.overall_status == STATUS_WARN
        else discord.Color.red()
    )
    embed = make_embed(
        title=f"🩺 Music Bot Voice & Network Diagnostics [{_diag_badge(report.overall_status)}]",
        description=f"Environment: **{env.hosting_environment}** • Generated `{report.generated_at}`",
        color=color,
    )

    sys_val = (
        f"**OS:** `{env.os_name} {env.os_version}`\n"
        f"**Virtualization:** `{env.virtualization}`\n"
        f"**Container:** `{env.container_runtime}`\n"
        f"**Arch / Python:** `{env.architecture}` / `Python {env.python_version}`"
    )
    embed.add_field(name="🖥️ System", value=sys_val[:1024], inline=False)

    iface_disp = ", ".join(net.interfaces[:2]) if net.interfaces else "N/A"
    net_lines = [
        f"**Interface / GW:** `{iface_disp}` | `{net.default_gateway_v4}`",
        f"**DNS:** {_diag_badge(net.dns_check.status)} ({net.dns_check.summary})" if net.dns_check else "**DNS:** N/A",
    ]
    if net.tcp_gateway_check:
        net_lines.append(f"**TCP 443:** {_diag_badge(net.tcp_gateway_check.status)} ({net.tcp_gateway_check.summary})")
    if net.ipv4_check:
        net_lines.append(f"**IPv4 / IPv6:** {_diag_badge(net.ipv4_check.status)} / {_diag_badge(net.ipv6_check.status) if net.ipv6_check else 'N/A'}")
    if net.udp_socket_check:
        net_lines.append(f"**UDP Socket:** {_diag_badge(net.udp_socket_check.status)} ({net.udp_socket_check.summary})")
    if net.udp_dns_roundtrip_check:
        net_lines.append(f"**UDP DNS (53):** {_diag_badge(net.udp_dns_roundtrip_check.status)} ({net.udp_dns_roundtrip_check.summary})")
    if net.udp_stun_roundtrip_check:
        net_lines.append(f"**UDP STUN:** {_diag_badge(net.udp_stun_roundtrip_check.status)} ({net.udp_stun_roundtrip_check.summary})")
    net_lines.append(f"**Upstream UDP:** `{net.upstream_udp_restriction}`")
    embed.add_field(name="🌐 Network", value="\n".join(net_lines)[:1024], inline=False)

    voice_deps_line = " | ".join(
        f"{k}: {_diag_badge(deps[k].status)}" for k in ("PyNaCl", "davey", "libopus") if k in deps
    )
    disc_val = (
        f"**Gateway:** {discord_info['Gateway']}\n"
        f"**Voice:** {discord_info['Voice Connection']}\n"
        f"**Library:** `{discord_info['discord.py']}` | **Crypto:** {discord_info['Encryption / DAVE']}\n"
        f"**Voice Deps:** {voice_deps_line}\n"
        f"**Last Error:** {discord_info['Last Voice Error']}"
    )
    embed.add_field(name="🎧 Discord", value=disc_val[:1024], inline=False)

    music_val = (
        f"**FFmpeg:** {_diag_badge(deps['ffmpeg'].status)} (`{deps['ffmpeg'].summary[:100]}`)\n"
        f"**yt-dlp:** {_diag_badge(deps['yt-dlp'].status)} (`{deps['yt-dlp'].summary}`)\n"
        f"**Sources:** {music_info['Audio Sources']}\n"
        f"**Player:** {music_info['Player State']}"
    )
    embed.add_field(name="🎵 Music", value=music_val[:1024], inline=False)

    adv_lines = [
        f"• **[{a.severity}] ({a.scope}) {a.issue}**\n  ↳ {a.solution}"
        for a in report.advice[:3]
    ]
    embed.add_field(name="🛠️ Troubleshooting", value="\n".join(adv_lines)[:1024], inline=False)

    if attach_report:
        import io
        report_txt = format_report_text(report)
        file_obj = discord.File(io.BytesIO(report_txt.encode("utf-8")), filename="music_diagnostics_report.txt")
        await interaction.followup.send(embed=embed, file=file_obj, ephemeral=True)
    else:
        await safe_respond(interaction, embed=embed, ephemeral=True)


# ==============================================================================
# STARTUP BANNER & TERMINAL STATUS DISPLAY
# ==============================================================================
STARTUP_BANNER_LINES = [
    "                         Made by Gamer Aditya",
    "",
    " .d8888b.                                                        d8888      888 d8b 888",
    "d88P  Y88b                                                      d88888      888 Y8P 888",
    "888    888                                                     d88P888      888     888",
    '888         8888b.  88888b.d88b.   .d88b.  888d888            d88P 888  .d88888 888 888888 888  888  8888b.',
    '888  88888     "88b 888 "888 "88b d8P  Y8b 888P"             d88P  888 d88" 888 888 888    888  888     "88b',
    "888    888 .d888888 888  888  888 88888888 888              d88P   888 888  888 888 888    888  888 .d888888",
    'Y88b  d88P 888  888 888  888  888 Y8b.     888             d8888888888 Y88b 888 888 Y88b.  Y88b 888 888  888',
    ' "Y8888P88 "Y888888 888  888  888  "Y8888  888   88888888 d88P     888  "Y88888 888  "Y888  "Y88888 "Y888888',
    "                                                                                                888",
    "                                                                                           Y8b d88P",
    '                                                                                            "Y88P"',
    "",
    "                     DISCORD MUSIC BOT",
    "                     POWERED BY GAMER ADITYA",
]


def _supports_ansi() -> bool:
    if os.getenv("NO_COLOR") is not None:
        return False
    if os.getenv("TERM", "").strip().lower() == "dumb":
        return False
    if os.getenv("FORCE_COLOR") is not None:
        return True
    try:
        if not sys.stdout.isatty():
            return False
    except Exception:
        return False
    if os.name == "nt":
        # Enable VT100 escape processing on modern Windows terminals if possible
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_ulong()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
                return True
        except Exception:
            return bool(os.getenv("WT_SESSION") or os.getenv("ANSICON"))
    return True


def _colorize(ansi_code: str, text: str) -> str:
    if not _supports_ansi():
        return text
    return f"\033[{ansi_code}m{text}\033[0m"


def print_status(level: str, message: str):
    tag = f"[{level}]"
    if level == "SUCCESS":
        prefix = _colorize("1;32", tag)
    elif level == "WARN":
        prefix = _colorize("1;33", tag)
    elif level == "ERROR":
        prefix = _colorize("1;31", tag)
    else:
        prefix = _colorize("1;36", tag)
    print(f"{prefix} {message}", flush=True)


def print_startup_banner():
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    print("", flush=True)
    for idx, line in enumerate(STARTUP_BANNER_LINES):
        if idx == 0:
            print(_colorize("1;33", line), flush=True)
        elif idx >= len(STARTUP_BANNER_LINES) - 2:
            print(_colorize("1;35", line), flush=True)
        else:
            print(_colorize("1;36", line), flush=True)
    print("", flush=True)


# ==============================================================================
# ENTRYPOINT
# ==============================================================================
async def main():
    print_startup_banner()
    print_status("INFO", "Music Bot is starting...")
    print_status("INFO", "Developer: Gamer Aditya")

    if not DISCORD_TOKEN or DISCORD_TOKEN == "your_discord_bot_token_here":
        print_status("ERROR", "Configuration: Missing or invalid DISCORD_TOKEN in .env")
        logger.critical("DISCORD_TOKEN is missing! Set DISCORD_TOKEN in .env before starting.")
        sys.exit(1)

    print_status("INFO", "Configuration: Loaded")

    # Verify Spotify OAuth credentials accurately without claiming connection before verification
    if SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET:
        sp_token = await spotify_resolver._fetch_token()
        if sp_token:
            print_status("INFO", "Spotify Integration: Enabled (Connected)")
        else:
            print_status("WARN", "Spotify Integration: Disabled (OAuth verification failed; public fallback active)")
    elif SPOTIFY_CLIENT_ID or SPOTIFY_CLIENT_SECRET:
        print_status("WARN", "Spotify Integration: Disabled (Incomplete credentials; both ID and Secret required)")
    else:
        print_status("INFO", "Spotify Integration: Disabled")

    print_status("INFO", f"Command Prefix: {COMMAND_PREFIX}")
    print_status("INFO", f"Footer: {FOOTER_TEXT}")
    print_status("INFO", "Initializing bot modules...")

    ffmpeg_ok, ffmpeg_detail = verify_ffmpeg()
    if ffmpeg_ok:
        logger.info("System FFmpeg verified: %s", ffmpeg_detail)
    else:
        print_status("WARN", f"FFmpeg check failed: {ffmpeg_detail}")
        logger.error("FFmpeg check failed: %s", ffmpeg_detail)

    if ensure_opus_loaded():
        logger.info("Opus audio encoder ready.")
    else:
        print_status("WARN", "Opus library could not be preloaded; install libopus0 on Linux for voice.")
        logger.warning("Opus library could not be preloaded; Discord voice may fail on Linux unless libopus0 is installed.")

    # Verify PyNaCl and davey voice crypto dependencies early
    try:
        import nacl.secret  # noqa: F401
        import davey  # noqa: F401
        logger.info("Voice crypto stack verified (PyNaCl + davey DAVE v%s).", getattr(davey, "DAVE_PROTOCOL_VERSION", "?"))
    except ImportError as dep_err:
        print_status("WARN", f"Voice dependency missing: {dep_err}. Voice connections may fail until installed.")
        logger.warning("Voice dependency missing: %s", dep_err)

    import signal
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, lambda: asyncio.create_task(bot.close()))
        except (NotImplementedError, AttributeError):
            pass

    print_status("INFO", "Discord Connection: Connecting...")
    try:
        async with bot:
            await bot.start(DISCORD_TOKEN)
    except discord.LoginFailure:
        print_status("ERROR", "Discord Connection: Authentication failed (invalid DISCORD_TOKEN)")
        logger.critical("Discord login failed: check DISCORD_TOKEN in .env.")
        sys.exit(1)
    except Exception as exc:
        print_status("ERROR", f"Discord Connection: Failed ({type(exc).__name__})")
        logger.critical("Bot terminated due to connection/startup error: %s", exc)
        sys.exit(1)
    finally:
        await spotify_resolver.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot execution terminated.")
    except SystemExit:
        logger.info("Bot execution terminated.")
        raise
