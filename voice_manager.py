"""
==============================================================================
DISCORD VOICE CONNECTION DIAGNOSTICS, LIFECYCLE & RECOVERY MANAGER
==============================================================================
Uses supported discord.py VoiceClient / VoiceProtocol APIs to:
- Prevent duplicate voice connections and connect/disconnect race conditions.
- Track exact voice handshake stages (Gateway -> WS -> UDP Discovery -> DAVE).
- Clean up stale VoiceClient sessions reliably before retrying.
- Recover transient voice drops with exponential backoff + queue preservation.
- Provide clear, actionable error diagnostics without hardcoding Discord IPs.
==============================================================================
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Optional

import discord

voice_logger = logging.getLogger("musicbot.voice")


class VoiceConnectionFailure(Exception):
    """Structured voice connection error with permanent/transient classification."""

    def __init__(self, message: str, *, permanent: bool = False, stage: str = "unknown", close_code: Optional[int] = None):
        super().__init__(message)
        self.permanent = permanent
        self.stage = stage
        self.close_code = close_code


@dataclass
class VoiceTelemetry:
    guild_id: int
    stage: str = "idle"
    channel_id: Optional[int] = None
    channel_name: str = ""
    endpoint: str = ""
    encryption_mode: str = ""
    dave_protocol_version: int = 0
    connect_attempts: int = 0
    reconnect_attempts: int = 0
    voice_state_updates: int = 0
    voice_server_updates: int = 0
    last_close_code: Optional[int] = None
    last_error: str = ""
    last_error_stage: str = ""
    last_error_at: str = ""
    last_connected_at: str = ""
    ip_discovery_completed: bool = False

    def record_error(self, message: str, stage: str = "", close_code: Optional[int] = None) -> None:
        self.last_error = message[:300]
        if stage:
            self.last_error_stage = stage
        else:
            self.last_error_stage = self.stage
        if close_code is not None:
            self.last_close_code = close_code
        self.last_error_at = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())


class DiagnosticVoiceClient(discord.VoiceClient):
    """
    Subclass of discord.VoiceClient that instruments official VoiceConnectionState
    events and Voice WebSocket hooks for accurate troubleshooting without altering
    discord.py internals or hardcoding voice endpoints.
    """

    def __init__(self, client: discord.Client, channel: discord.abc.Connectable) -> None:
        self._diag_telemetry: Optional[VoiceTelemetry] = getattr(client, "_voice_manager", None) and client._voice_manager.get_telemetry(channel.guild.id)  # type: ignore[attr-defined]
        if self._diag_telemetry:
            self._diag_telemetry.channel_id = getattr(channel, "id", None)
            self._diag_telemetry.channel_name = getattr(channel, "name", "")
            self._diag_telemetry.stage = "initializing"
            self._diag_telemetry.ip_discovery_completed = False
        super().__init__(client, channel)

    def create_connection_state(self):
        from discord.voice_state import VoiceConnectionState
        return VoiceConnectionState(self, hook=self._voice_ws_hook)

    async def on_voice_state_update(self, data: Dict[str, Any]) -> None:
        ch_id = data.get("channel_id")
        if self._diag_telemetry:
            self._diag_telemetry.voice_state_updates += 1
            if ch_id is None:
                self._diag_telemetry.stage = "voice_state_cleared"
            else:
                self._diag_telemetry.stage = "got_voice_state_update"
        voice_logger.debug(
            "Gateway VOICE_STATE_UPDATE guild=%s channel=%s session_present=%s",
            self.guild.id,
            ch_id,
            bool(data.get("session_id")),
        )
        await super().on_voice_state_update(data)

    async def on_voice_server_update(self, data: Dict[str, Any]) -> None:
        endpoint = data.get("endpoint") or ""
        if self._diag_telemetry:
            self._diag_telemetry.voice_server_updates += 1
            if endpoint:
                self._diag_telemetry.endpoint = endpoint.removeprefix("wss://")
            self._diag_telemetry.stage = "got_voice_server_update"
        voice_logger.info(
            "Gateway VOICE_SERVER_UPDATE guild=%s endpoint=%s",
            self.guild.id,
            endpoint or "<awaiting-endpoint>",
        )
        await super().on_voice_server_update(data)

    async def _voice_ws_hook(self, ws: Any, msg: Dict[str, Any]) -> None:
        op = msg.get("op")
        data = msg.get("d") or {}
        if not self._diag_telemetry:
            return

        if op == ws.READY:
            modes = data.get("modes") or []
            self._diag_telemetry.stage = "udp_ip_discovery"
            voice_logger.info(
                "Voice WS READY guild=%s port=%s modes=%d (starting UDP IP discovery)",
                self.guild.id,
                data.get("port"),
                len(modes),
            )
        elif op == ws.SESSION_DESCRIPTION:
            self._diag_telemetry.ip_discovery_completed = True
            self._diag_telemetry.encryption_mode = str(data.get("mode") or "")
            self._diag_telemetry.dave_protocol_version = int(data.get("dave_protocol_version") or 0)
            self._diag_telemetry.stage = "connected"
            self._diag_telemetry.last_connected_at = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
            voice_logger.info(
                "Voice SESSION_DESCRIPTION guild=%s mode=%s dave_v=%s",
                self.guild.id,
                self._diag_telemetry.encryption_mode,
                self._diag_telemetry.dave_protocol_version,
            )
        elif op == ws.RESUMED:
            self._diag_telemetry.stage = "connected"
            voice_logger.info("Voice WS RESUMED guild=%s", self.guild.id)


def classify_voice_error(exc: Exception, stage: str = "unknown") -> VoiceConnectionFailure:
    """Classifies voice connection exceptions into actionable, user-safe errors."""
    raw = str(exc).strip()
    low = raw.lower()

    if isinstance(exc, VoiceConnectionFailure):
        return exc

    if isinstance(exc, discord.ConnectionClosed):
        code = getattr(exc, "code", None)
        if code == 4017:
            return VoiceConnectionFailure(
                "Discord requires DAVE E2EE voice encryption (Close Code 4017). Ensure `davey` and `discord.py>=2.7.0` are installed.",
                permanent=True,
                stage=stage,
                close_code=code,
            )
        if code == 4021:
            return VoiceConnectionFailure(
                "Voice connection was rate-limited by Discord (Close Code 4021). Wait a moment before reconnecting.",
                permanent=True,
                stage=stage,
                close_code=code,
            )
        if code == 4006:
            return VoiceConnectionFailure(
                "Voice session invalidated (Close Code 4006). Retrying with a fresh voice session.",
                permanent=False,
                stage=stage,
                close_code=code,
            )
        if code in (4014, 4022):
            return VoiceConnectionFailure(
                f"Voice channel disconnected by Discord (Close Code {code}).",
                permanent=False,
                stage=stage,
                close_code=code,
            )
        return VoiceConnectionFailure(
            f"Discord Voice WebSocket closed (code {code}).",
            permanent=False,
            stage=stage,
            close_code=code,
        )

    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        if stage in ("udp_ip_discovery", "got_voice_server_update", "got_both_voice_updates", "websocket_connected"):
            return VoiceConnectionFailure(
                f"Voice connection timed out during `{stage}`. This usually indicates outbound UDP return packets are blocked by a firewall/container/provider. Run `/musicdiagnostics` to check UDP.",
                permanent=False,
                stage=stage,
            )
        return VoiceConnectionFailure(
            f"Voice handshake timed out at stage `{stage}` waiting for Discord Gateway/Voice response.",
            permanent=False,
            stage=stage,
        )

    if isinstance(exc, discord.ClientException):
        if "already connected" in low:
            return VoiceConnectionFailure(
                "Stale voice session detected; cleaning up before retrying.",
                permanent=False,
                stage=stage,
            )
        return VoiceConnectionFailure(raw[:220], permanent=True, stage=stage)

    if "pynacl" in low:
        return VoiceConnectionFailure(
            "PyNaCl library is missing or failed to load (required for Discord voice).",
            permanent=True,
            stage=stage,
        )
    if "davey" in low:
        return VoiceConnectionFailure(
            "davey library is missing (required for Discord DAVE E2EE voice).",
            permanent=True,
            stage=stage,
        )
    if isinstance(exc, OSError):
        return VoiceConnectionFailure(
            f"OS network/UDP socket error during voice setup ({type(exc).__name__}: {raw[:140]}).",
            permanent=False,
            stage=stage,
        )

    return VoiceConnectionFailure(
        f"Voice connection failed ({type(exc).__name__}: {raw[:180]}).",
        permanent=False,
        stage=stage,
    )


class VoiceConnectionManager:
    """Coordinates safe voice connections, cleanup, telemetry, and bounded recovery."""

    def __init__(self, bot: discord.Client, ensure_opus_fn: Callable[[], bool]) -> None:
        self.bot = bot
        self.ensure_opus_fn = ensure_opus_fn
        self._connect_locks: Dict[int, asyncio.Lock] = {}
        self._telemetry: Dict[int, VoiceTelemetry] = {}
        self._recovery_tasks: Dict[int, asyncio.Task] = {}
        self._intentional_disconnects: set[int] = set()
        self.last_global_error: str = ""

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
            voice_logger.info("Cleaning up stale VoiceClient in guild=%s", guild.id)
            try:
                await asyncio.wait_for(voice.disconnect(force=True), timeout=5.0)
            except Exception as exc:
                voice_logger.debug("Stale voice disconnect cleanup ignored in guild=%s: %s", guild.id, exc)
                try:
                    voice.cleanup()
                except Exception:
                    pass
            await asyncio.sleep(0.5)

    async def ensure_connected(
        self,
        guild: discord.Guild,
        target_channel: discord.VoiceChannel | discord.StageChannel,
        *,
        timeout: float = 35.0,
        max_attempts: int = 3,
    ) -> discord.VoiceClient:
        lock = self.get_lock(guild.id)
        async with lock:
            telemetry = self.get_telemetry(guild.id)

            perms = target_channel.permissions_for(guild.me)
            if not perms.view_channel or not perms.connect:
                raise VoiceConnectionFailure(
                    f"Missing permission to view or join **{target_channel.name}**.",
                    permanent=True,
                    stage="permissions",
                )
            if not perms.speak:
                raise VoiceConnectionFailure(
                    f"Missing **Speak** permission in **{target_channel.name}**.",
                    permanent=True,
                    stage="permissions",
                )

            if not self.ensure_opus_fn():
                raise VoiceConnectionFailure(
                    "Opus audio encoder (libopus) could not be loaded on this server.",
                    permanent=True,
                    stage="opus_check",
                )

            voice = guild.voice_client
            if voice is not None:
                if voice.is_connected():
                    if voice.channel and voice.channel.id != target_channel.id:
                        raise VoiceConnectionFailure(
                            f"Already active in **{voice.channel.name}**. Join there or use `/disconnect`.",
                            permanent=True,
                            stage="channel_conflict",
                        )
                    return voice
                await self._cleanup_stale_voice(guild)

            self._intentional_disconnects.discard(guild.id)
            last_failure: Optional[VoiceConnectionFailure] = None

            for attempt in range(1, max_attempts + 1):
                telemetry.connect_attempts += 1
                telemetry.channel_id = target_channel.id
                telemetry.channel_name = target_channel.name
                voice_logger.info(
                    "Voice connect attempt %d/%d guild=%s channel=%s (%s)",
                    attempt,
                    max_attempts,
                    guild.id,
                    target_channel.id,
                    target_channel.name,
                )

                try:
                    vc = await target_channel.connect(
                        timeout=timeout,
                        reconnect=True,
                        self_deaf=True,
                        cls=DiagnosticVoiceClient,
                    )
                    if vc and vc.is_connected():
                        telemetry.stage = "connected"
                        telemetry.last_error = ""
                        voice_logger.info(
                            "Voice connected guild=%s channel=%s endpoint=%s mode=%s dave_v=%s",
                            guild.id,
                            target_channel.id,
                            telemetry.endpoint,
                            telemetry.encryption_mode,
                            telemetry.dave_protocol_version,
                        )
                        return vc
                    raise VoiceConnectionFailure("VoiceClient returned disconnected state.", permanent=False, stage=telemetry.stage)

                except Exception as exc:
                    failure = classify_voice_error(exc, stage=telemetry.stage)
                    last_failure = failure
                    telemetry.record_error(str(failure), stage=failure.stage, close_code=failure.close_code)
                    self.last_global_error = f"[Guild {guild.id}] {failure}"
                    voice_logger.warning(
                        "Voice connect attempt %d/%d failed guild=%s stage=%s code=%s: %s",
                        attempt,
                        max_attempts,
                        guild.id,
                        failure.stage,
                        failure.close_code,
                        failure,
                    )
                    await self._cleanup_stale_voice(guild)

                    if failure.permanent or attempt >= max_attempts:
                        break

                    # Exponential backoff with jitter
                    delay = min(15.0, (1.5 * (2 ** (attempt - 1))) + random.uniform(0.1, 0.7))
                    voice_logger.info("Retrying voice connection for guild=%s in %.2fs...", guild.id, delay)
                    await asyncio.sleep(delay)

            assert last_failure is not None
            raise last_failure

    async def disconnect_clean(self, guild: discord.Guild, *, force: bool = True) -> None:
        self.mark_intentional_disconnect(guild.id)
        voice = guild.voice_client
        if voice is not None:
            try:
                await asyncio.wait_for(voice.disconnect(force=force), timeout=8.0)
            except Exception as exc:
                voice_logger.debug("Error during clean disconnect in guild=%s: %s", guild.id, exc)
                try:
                    voice.cleanup()
                except Exception:
                    pass
        telemetry = self.get_telemetry(guild.id)
        telemetry.stage = "disconnected"

    async def _was_kicked_by_moderator(self, guild: discord.Guild) -> bool:
        """Best-effort check if bot was manually disconnected via Discord UI (never required)."""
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
            telemetry = self.get_telemetry(guild.id)
            try:
                # Allow discord.py internal 4015/4014 reconnect a brief moment first
                await asyncio.sleep(2.0)

                if not check_should_recover():
                    return

                if await self._was_kicked_by_moderator(guild):
                    voice_logger.info("Detected moderator voice disconnect in guild=%s; skipping auto-recovery.", guild.id)
                    await on_give_up("Disconnected from voice by a server moderator.")
                    return

                existing_vc = guild.voice_client
                if existing_vc and existing_vc.is_connected():
                    voice_logger.info("Voice already recovered internally in guild=%s.", guild.id)
                    await on_reconnected(existing_vc)
                    return

                for attempt in range(1, max_attempts + 1):
                    if not check_should_recover():
                        return

                    channel = guild.get_channel(channel_id)
                    if not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
                        await on_give_up("Voice channel no longer exists.")
                        return

                    telemetry.reconnect_attempts += 1
                    voice_logger.info(
                        "Voice recovery attempt %d/%d guild=%s channel=%s",
                        attempt,
                        max_attempts,
                        guild.id,
                        channel_id,
                    )
                    try:
                        vc = await self.ensure_connected(guild, channel, timeout=30.0, max_attempts=1)
                        await on_reconnected(vc)
                        return
                    except VoiceConnectionFailure as err:
                        if err.permanent or attempt >= max_attempts:
                            await on_give_up(str(err))
                            return
                        delay = min(20.0, (2.0 * (2 ** (attempt - 1))) + random.uniform(0.1, 0.8))
                        await asyncio.sleep(delay)
            except asyncio.CancelledError:
                pass
            finally:
                self._recovery_tasks.pop(guild.id, None)

        self._recovery_tasks[guild.id] = asyncio.create_task(_recover(), name=f"voice-recovery-{guild.id}")
