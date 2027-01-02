"""Client-initiated Sendspin protocol transport backed by aiosendspin.

Never advertises `_sendspin._tcp`, never connects by discovery alone, and only
connects to explicitly approved `(server_url, expected_server_id)` pairs using
persistent opaque UUID client identities and SQLite-backed pairing records.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .runtime import Database

try:
    from aiosendspin.client import SendspinClient
    from aiosendspin.client.models import AudioFormat, PairingSupport
    from aiosendspin.models.artwork import (
        ArtworkChannel,
        ArtworkSource,
        ArtworkStatePayload,
        PictureFormat,
    )
    from aiosendspin.models.core import (
        DeviceInfo,
        GroupUpdatePayload,
        ServerCommandPayload,
        ServerStatePayload,
        StreamClearMessage,
        StreamStartMessage,
    )
    from aiosendspin.models.player import (
        ClientHelloPlayerSupport,
        SupportedAudioFormat,
    )
    from aiosendspin.models.types import (
        AudioCodec,
        MediaCommand,
        PlayerCommand,
        Roles,
    )
    from aiosendspin.noise.keys import Identity
    from aiosendspin.noise.trust_store import (
        FileClientPairingStore,
        InMemoryClientPairingStore,
    )

    HAS_AIOSENDSPIN = True
except ImportError:  # pragma: no cover - optional runtime guard
    HAS_AIOSENDSPIN = False

# Reserve time for cold Bluetooth and PipeWire startup before the first frame.
CLIENT_REQUIRED_LEAD_TIME_MS = 2600.0
CLIENT_MIN_BUFFER_MS = 500.0
# Leave room for clock lead and packet boundaries inside the six-second window.
# The slowest advertised PCM format consumes 44,100 stereo frames per second.
CLIENT_BUFFER_BYTES = 3 * 44100 * 2 * 2
PAIRING_DISPLAY_SECONDS = 120


def _persistent_identity(db: Database, speaker_id: str, _client_id: str) -> Any:
    """Load or generate a CSPRNG Noise static keypair per speaker (never from client_id)."""
    raw = db.sendspin_pairing(speaker_id)
    seed_hex = raw.get("identity_seed")
    if isinstance(seed_hex, str) and len(seed_hex) == 64:
        seed = bytes.fromhex(seed_hex)
    else:
        seed = os.urandom(32)
        raw["identity_seed"] = seed.hex()
        db.save_sendspin_pairing(speaker_id, raw)
    return Identity.from_private_bytes(seed)


@dataclass
class _PairingDisplay:
    """Keep the current round in memory only, scoped to one client connection."""

    request_id: str | None = field(default=None, repr=False)
    code: str | None = field(default=None, repr=False)
    expiry: asyncio.TimerHandle | None = None
    cancelling: asyncio.Task[None] | None = None

    def clear(self) -> None:
        if self.expiry is not None:
            self.expiry.cancel()
            self.expiry = None
        self.code = self.request_id = None

    async def display(self, pairing_code: str | None, *, grouped: str | None) -> None:
        if self.request_id:
            self.code = grouped if pairing_code else None


class AioSendspinTransport:
    """Wraps one SendspinClient per speaker for client-initiated server sessions."""

    def __init__(self, db: Database, state_dir: Path | None = None) -> None:
        self._db = db
        self._state_dir = state_dir
        self._displays: dict[str, _PairingDisplay] = {}
        self._clients: dict[str, Any] = {}
        self._connected_targets: dict[str, tuple[str, str]] = {}
        self._protocol_ids: dict[str, str] = {}
        self._connect_locks: dict[str, asyncio.Lock] = {}

    def _pairing_path(self, client_id: str) -> Path | None:
        if self._state_dir is None:
            return None
        return self._state_dir / f"sendspin-{client_id}.json"

    async def connect(
        self,
        speaker_id: str,
        client_id: str,
        client_name: str,
        server_url: str,
        server_id: str,
        callbacks: dict[str, Callable],
    ) -> None:
        if not HAS_AIOSENDSPIN:
            raise RuntimeError("aiosendspin is not installed")
        lock = self._connect_locks.setdefault(speaker_id, asyncio.Lock())
        async with lock:
            await self._disconnect_unlocked(speaker_id)
            identity = _persistent_identity(self._db, speaker_id, client_id)
            pairing_path = self._pairing_path(client_id)
            if pairing_path is not None:
                pairing_store: Any = await FileClientPairingStore.open(pairing_path)
                if pairing_path.exists():
                    with contextlib.suppress(OSError):
                        pairing_path.chmod(0o600)
            else:
                pairing_store = InMemoryClientPairingStore()
            # Only advertise PCM formats we decode directly without extra libraries.
            supported_formats = [
                SupportedAudioFormat(
                    codec=AudioCodec.PCM, channels=2, sample_rate=48000, bit_depth=16
                ),
                SupportedAudioFormat(
                    codec=AudioCodec.PCM, channels=2, sample_rate=44100, bit_depth=16
                ),
            ]
            player_support = ClientHelloPlayerSupport(
                supported_formats=supported_formats,
                buffer_capacity=CLIENT_BUFFER_BYTES,
                supported_commands=[PlayerCommand.VOLUME, PlayerCommand.MUTE],
            )
            display = _PairingDisplay()
            artwork_state = ArtworkStatePayload(
                channels=[
                    ArtworkChannel(
                        source=ArtworkSource.ALBUM,
                        format=PictureFormat.JPEG,
                        width=512,
                        height=512,
                    )
                ]
            )
            client = SendspinClient(
                identity,
                client_name,
                [Roles.PLAYER, Roles.METADATA, Roles.CONTROLLER, Roles.ARTWORK],
                pairing_store=pairing_store,
                pairing_support=PairingSupport(pairing_code_display=display.display),
                device_info=DeviceInfo(product_name="Bluadio"),
                player_support=player_support,
                artwork_state=artwork_state,
                initial_volume=50,
                initial_muted=False,
                output_delay_ms=0.0,
                state_supported_commands=[PlayerCommand.VOLUME, PlayerCommand.MUTE],
                required_lead_time_ms=CLIENT_REQUIRED_LEAD_TIME_MS,
                min_buffer_ms=CLIENT_MIN_BUFFER_MS,
            )

            start_cb = callbacks.get("stream_start")
            if start_cb is not None:

                def _on_start(msg: StreamStartMessage) -> None:
                    player = getattr(msg.payload, "player", None)
                    if player is None:
                        return
                    start_cb(
                        {
                            "codec": getattr(player.codec, "value", str(player.codec)),
                            "sample_rate": player.sample_rate,
                            "channels": player.channels,
                            "bit_depth": player.bit_depth,
                        }
                    )

                client.add_stream_start_listener(_on_start)

            clear_cb = callbacks.get("stream_clear")
            artwork_clear_cb = callbacks.get("artwork_clear")
            if clear_cb is not None or artwork_clear_cb is not None:

                def _on_clear(msg: StreamClearMessage) -> None:
                    roles = getattr(msg.payload, "roles", None)
                    role_names = (
                        [getattr(r, "value", str(r)) for r in roles]
                        if roles is not None
                        else None
                    )
                    if artwork_clear_cb is not None and (
                        role_names is None or "artwork" in role_names
                    ):
                        artwork_clear_cb()
                    if clear_cb is None:
                        return
                    if role_names is not None and "player" not in role_names:
                        return
                    clear_cb(getattr(msg.payload, "from_timestamp", None))

                client.add_stream_clear_listener(_on_clear)

            end_cb = callbacks.get("stream_end")
            if end_cb is not None or artwork_clear_cb is not None:

                def _on_end(roles: list[str] | None) -> None:
                    role_names = (
                        [getattr(r, "value", str(r)) for r in roles]
                        if roles is not None
                        else None
                    )
                    if artwork_clear_cb is not None and (
                        role_names is None or "artwork" in role_names
                    ):
                        artwork_clear_cb()
                    if end_cb is None:
                        return
                    if role_names is not None and "player" not in role_names:
                        return
                    end_cb(roles)

                client.add_stream_end_listener(_on_end)

            artwork_cb = callbacks.get("artwork")
            if artwork_cb is not None:

                def _on_artwork(channel: int, payload: bytes) -> None:
                    artwork_cb(channel, payload)

                client.add_artwork_listener(_on_artwork)

            chunk_cb = callbacks.get("audio_chunk")
            if chunk_cb is not None:

                def _on_chunk(
                    timestamp_us: int,
                    payload: bytes,
                    audio_format: AudioFormat,
                    _send_ahead: int,
                ) -> None:
                    pcm = audio_format.pcm_format
                    chunk_cb(
                        timestamp_us,
                        payload,
                        {
                            "codec": getattr(
                                audio_format.codec, "value", str(audio_format.codec)
                            ),
                            "sample_rate": pcm.sample_rate,
                            "channels": pcm.channels,
                            "bit_depth": pcm.bit_depth,
                        },
                    )

                client.add_audio_chunk_listener(_on_chunk)

            group_cb = callbacks.get("group_update")
            if group_cb is not None:

                def _on_group(payload: GroupUpdatePayload) -> None:
                    group_cb(
                        {
                            "group_id": getattr(payload, "group_id", None),
                            "group_name": getattr(payload, "group_name", None),
                            "playback_state": (
                                getattr(
                                    payload.playback_state,
                                    "value",
                                    payload.playback_state,
                                )
                                if getattr(payload, "playback_state", None) is not None
                                else None
                            ),
                            "group_scope": getattr(payload, "group_scope", "unknown"),
                        }
                    )

                client.add_group_update_listener(_on_group)

            meta_cb = callbacks.get("metadata")
            if meta_cb is not None:

                def _on_metadata(payload: ServerStatePayload | None) -> None:
                    meta = getattr(payload, "metadata", None) if payload else None
                    if meta is None:
                        meta_cb(None)
                        return
                    progress = getattr(meta, "progress", None)
                    meta_cb(
                        {
                            "timestamp": getattr(meta, "timestamp", None),
                            "title": getattr(meta, "title", None),
                            "artist": getattr(meta, "artist", None),
                            "album": getattr(meta, "album", None),
                            "progress": (
                                {
                                    "track_progress": getattr(
                                        progress, "track_progress", 0
                                    ),
                                    "track_duration": getattr(
                                        progress, "track_duration", 0
                                    ),
                                    "playback_speed": getattr(
                                        progress, "playback_speed", 0
                                    ),
                                }
                                if progress is not None
                                else None
                            ),
                        }
                    )

                client.add_metadata_listener(_on_metadata)

            ctrl_cb = callbacks.get("controller_state")
            if ctrl_cb is not None:

                def _on_controller(payload: ServerStatePayload | None) -> None:
                    ctrl = getattr(payload, "controller", None) if payload else None
                    if ctrl is None:
                        ctrl_cb(None)
                        return
                    supported = [
                        getattr(cmd, "value", str(cmd))
                        for cmd in (getattr(ctrl, "supported_commands", None) or [])
                    ]
                    ctrl_cb(
                        {
                            "supported_commands": supported,
                            "active": True,
                        }
                    )

                client.add_controller_state_listener(_on_controller)

            cmd_cb = callbacks.get("server_command")
            if cmd_cb is not None:

                def _on_cmd(payload: ServerCommandPayload) -> None:
                    player = getattr(payload, "player", None)
                    if player is None:
                        return
                    cmd = getattr(player, "command", None)
                    cmd_cb(
                        {
                            "command": getattr(cmd, "value", str(cmd)) if cmd else None,
                            "volume": getattr(player, "volume", None),
                            "mute": getattr(player, "mute", None),
                        }
                    )

                client.add_server_command_listener(_on_cmd)

            disc_cb = callbacks.get("disconnect")

            def disconnected(*args: Any) -> None:
                display.clear()
                if disc_cb and self._clients.get(speaker_id) is client:
                    disc_cb(*args)

            client.add_disconnect_listener(disconnected)
            try:
                await client.connect(server_url, expected_server_id=server_id)
            except BaseException:
                with contextlib.suppress(Exception):
                    await client.disconnect()
                raise
            self._displays[speaker_id] = display
            self._clients[speaker_id] = client
            self._connected_targets[speaker_id] = (server_url, server_id)
            self._protocol_ids[speaker_id] = str(identity.peer_id)

    async def pairing(self, speaker_id: str, action: str, request_id: str) -> dict:
        """Expose a code only to the flow that opened this window."""
        display = self._displays.get(speaker_id)
        target = self.connected_server(speaker_id)
        if display is None or target is None or speaker_id not in self._clients:
            return {"status": "disconnected"}
        client: SendspinClient = self._clients[speaker_id]
        paired = await client.pairing_store.record_by_server_id(target[1])
        if not client.connected or self._displays.get(speaker_id) is not display:
            return {"status": "disconnected"}
        if paired is not None:
            client.close_pairing_window()
            display.clear()
            return {"status": "paired"}
        if display.cancelling is not None:
            return {"status": "expired"}
        if action == "start" and not display.request_id:
            client.open_pairing_window()
            display.request_id = request_id

            async def cancel_expired() -> None:
                try:
                    await client.cancel_pairing()
                except Exception:
                    # Never reuse a client whose previous attempt may still be active.
                    if self._displays.get(speaker_id) is display:
                        self._displays.pop(speaker_id)
                    with contextlib.suppress(Exception):
                        await client.disconnect()
                finally:
                    display.cancelling = None

            def expire() -> None:
                display.clear()
                client.close_pairing_window()
                display.cancelling = asyncio.create_task(cancel_expired())

            display.expiry = asyncio.get_running_loop().call_later(
                PAIRING_DISPLAY_SECONDS, expire
            )
        if request_id != display.request_id:
            return {"status": "expired"}
        if action == "cancel":
            display.clear()
            client.close_pairing_window()
            await client.cancel_pairing()
            return {"status": "cancelled"}
        if display.code:
            return {"status": "code", "code": display.code}
        return {"status": "waiting"}

    async def send_player_state(
        self,
        speaker_id: str,
        *,
        available: bool,
        volume: int,
        muted: bool,
    ) -> None:
        client = self._clients.get(speaker_id)
        if client is None or not client.connected:
            # The manager must not cache an unavailable report we never sent.
            raise RuntimeError("Sendspin server not connected")
        await client.send_player_state(
            available=available,
            volume=max(0, min(100, int(volume))),
            muted=bool(muted),
        )

    async def send_group_command(
        self,
        speaker_id: str,
        command: str,
        **kwargs: object,
    ) -> None:
        client = self._clients.get(speaker_id)
        if client is None or not client.connected:
            raise RuntimeError("Sendspin server not connected")
        if HAS_AIOSENDSPIN:
            cmd: Any = MediaCommand(command)
        else:  # pragma: no cover
            cmd = command
        await client.send_group_command(cmd, **kwargs)

    def set_required_lead_time_ms(self, speaker_id: str, lead_time_ms: float) -> bool:
        client = self._clients.get(speaker_id)
        if client is None or not client.connected:
            return False
        client.set_required_lead_time_ms(float(lead_time_ms))
        return True

    def compute_play_time_us(
        self, speaker_id: str, server_timestamp_us: int
    ) -> int | None:
        client = self._clients.get(speaker_id)
        if client is None or not client.connected:
            return None
        if not client.is_time_synchronized():
            return None
        return int(client.compute_play_time(server_timestamp_us))

    def now_us(self, speaker_id: str) -> int:
        client = self._clients.get(speaker_id)
        if client is not None:
            return int(client.now_us())
        return int(asyncio.get_running_loop().time() * 1_000_000)

    def is_time_synchronized(self, speaker_id: str) -> bool:
        client = self._clients.get(speaker_id)
        return bool(client is not None and client.is_time_synchronized())

    def is_connected(self, speaker_id: str) -> bool:
        client = self._clients.get(speaker_id)
        return bool(client is not None and client.connected)

    def connected_server(self, speaker_id: str) -> tuple[str, str] | None:
        if not self.is_connected(speaker_id):
            return None
        return self._connected_targets.get(speaker_id)

    def protocol_client_id(self, speaker_id: str) -> str | None:
        cached = self._protocol_ids.get(speaker_id)
        if cached:
            return cached
        if not HAS_AIOSENDSPIN:
            return None
        raw = self._db.sendspin_pairing(speaker_id)
        seed_hex = raw.get("identity_seed")
        if isinstance(seed_hex, str) and len(seed_hex) == 64:
            with contextlib.suppress(ValueError):
                peer_id = str(
                    Identity.from_private_bytes(bytes.fromhex(seed_hex)).peer_id
                )
                self._protocol_ids[speaker_id] = peer_id
                return peer_id
        return None

    async def _disconnect_unlocked(self, speaker_id: str) -> None:
        display = self._displays.pop(speaker_id, None)
        if display:
            display.clear()
        client = self._clients.get(speaker_id)
        if client is None:
            self._connected_targets.pop(speaker_id, None)
            return
        await client.disconnect()
        if client.connected:
            raise RuntimeError("Sendspin client remained connected after disconnect")
        self._clients.pop(speaker_id, None)
        self._connected_targets.pop(speaker_id, None)

    async def disconnect(self, speaker_id: str) -> None:
        lock = self._connect_locks.setdefault(speaker_id, asyncio.Lock())
        async with lock:
            await self._disconnect_unlocked(speaker_id)

    async def remove_client(self, speaker_id: str, client_id: str) -> None:
        await self.disconnect(speaker_id)
        self._protocol_ids.pop(speaker_id, None)
        pairing_path = self._pairing_path(client_id)
        if pairing_path is not None:
            with contextlib.suppress(OSError):
                pairing_path.unlink(missing_ok=True)
