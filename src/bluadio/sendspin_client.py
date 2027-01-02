"""Client-initiated Sendspin protocol transport backed by aiosendspin.

Never advertises `_sendspin._tcp`, never connects by discovery alone, and only
connects to explicitly approved `(server_url, expected_server_id)` pairs using
persistent opaque UUID client identities and SQLite-backed pairing records.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as pkg_version
from ipaddress import AddressValueError, IPv4Address
from pathlib import Path
from typing import Any

import aiohttp
from yarl import URL
from zeroconf import IPVersion, ServiceStateChange, Zeroconf
from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

from .device_info import clean_text, trim_utf8
from .runtime import Database

try:
    from aiosendspin.client import SendspinClient
    from aiosendspin.client.models import AudioFormat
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
    from aiosendspin.noise.driver import (
        SENTINEL_PSK,
        HandshakeAbortedError,
        NoiseCipherSuite,
        run_handshake_client,
    )
    from aiosendspin.noise.keys import Identity, generate_psk, psk_id_for
    from aiosendspin.noise.pairing_token import PSKPairingToken, encode_psk_token
    from aiosendspin.noise.trust_store import (
        FileClientPairingStore,
        InMemoryClientPairingStore,
        PairingPsk,
        PskCategory,
        ResolvedPsk,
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
PAIRING_TOKEN_SECONDS = 300
SENDSPIN_SERVER_SERVICE = "_sendspin-server._tcp.local."
MAX_DISCOVERED_SERVERS = 32
_PAIRING_POLL_SECONDS = 0.5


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


def _clean_text(value: object, *, limit: int = 64) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value if ch.isprintable()).strip()[:limit]


def _pick_ipv4(addresses: list[str]) -> str | None:
    fallback: str | None = None
    for raw in addresses:
        try:
            ip = IPv4Address(raw)
        except AddressValueError:
            continue
        if ip.is_unspecified or ip.is_multicast:
            continue
        if not ip.is_loopback and not ip.is_link_local:
            return str(ip)
        if ip.is_loopback and fallback is None:
            fallback = str(ip)
    return fallback


def _parse_server_info(info: AsyncServiceInfo) -> dict[str, Any] | None:
    suffix = f".{SENDSPIN_SERVER_SERVICE}"
    if not info.name.endswith(suffix):
        return None
    server_id = info.name[: -len(suffix)].strip()
    if (
        not server_id
        or not server_id.isascii()
        or any(ch.isspace() or ord(ch) < 32 for ch in server_id)
    ):
        return None
    host = _pick_ipv4(info.parsed_addresses(IPVersion.V4Only))
    port = info.port
    if not host or type(port) is not int or not (1 <= port <= 65535):
        return None
    props: dict[str, str] = {}
    if info.properties:
        for raw_k, raw_v in info.properties.items():
            key = (
                raw_k.decode("utf-8", errors="ignore")
                if isinstance(raw_k, bytes)
                else str(raw_k)
            )
            if raw_v is None:
                continue
            val = (
                raw_v.decode("utf-8", errors="ignore")
                if isinstance(raw_v, bytes)
                else str(raw_v)
            )
            props[key] = val
    path = props.get("path") or "/sendspin"
    if (
        not path.startswith("/")
        or any(ch.isspace() or ord(ch) < 32 for ch in path)
        or "#" in path
    ):
        return None
    url = str(URL.build(scheme="ws", host=host, port=port, path=path))
    if any(ch.isspace() or ord(ch) < 32 for ch in url) or "#" in url:
        return None
    name = _clean_text(props.get("name")) or "Sendspin Server"
    return {
        "server_id": server_id,
        "url": url,
        "name": name,
        "host": host,
        "port": port,
        "path": path,
    }


async def discover_sendspin_servers(timeout_s: float = 2.5) -> list[dict[str, Any]]:
    """Browse `_sendspin-server._tcp.local.` without connecting or approving."""
    timeout_s = max(0.1, min(4.5, float(timeout_s)))
    names: set[str] = set()

    def _on_state_change(
        zeroconf: Zeroconf,
        service_type: str,
        name: str,
        state_change: ServiceStateChange,
    ) -> None:
        del zeroconf, service_type
        if state_change in (ServiceStateChange.Added, ServiceStateChange.Updated):
            names.add(name)
        elif state_change is ServiceStateChange.Removed:
            names.discard(name)

    try:
        async with AsyncZeroconf(ip_version=IPVersion.V4Only) as azc:
            browser = AsyncServiceBrowser(
                azc.zeroconf,
                SENDSPIN_SERVER_SERVICE,
                handlers=[_on_state_change],
            )
            try:
                await asyncio.sleep(timeout_s)
                found: list[dict[str, Any]] = []
                seen: set[tuple[str, str]] = set()
                for name in sorted(names):
                    info = AsyncServiceInfo(SENDSPIN_SERVER_SERVICE, name)
                    if not await info.async_request(azc.zeroconf, 1500):
                        continue
                    parsed = _parse_server_info(info)
                    if parsed is None:
                        continue
                    key = (parsed["server_id"], parsed["url"])
                    if key in seen:
                        continue
                    seen.add(key)
                    found.append(parsed)
                    if len(found) >= MAX_DISCOVERED_SERVERS:
                        break
            finally:
                await browser.async_cancel()
    except (OSError, RuntimeError):
        return []
    found.sort(key=lambda item: (item["name"].lower(), item["url"]))
    return found


async def probe_sendspin_server(url: str, timeout_s: float = 4.0) -> dict[str, str]:
    """Read server_id and friendly name via Noise + server/hello without registering."""
    if not HAS_AIOSENDSPIN:
        raise RuntimeError("aiosendspin is not installed")
    timeout_s = max(0.5, min(5.5, float(timeout_s)))
    sentinel_id = psk_id_for(SENTINEL_PSK)

    async def _sentinel_only(psk_id: str, category: PskCategory) -> ResolvedPsk | None:
        if category is PskCategory.SENTINEL and psk_id == sentinel_id:
            return ResolvedPsk(psk_id, SENTINEL_PSK, PskCategory.SENTINEL)
        return None

    ephemeral = Identity.generate()
    encrypted_ws: Any = None
    raw_ws: aiohttp.ClientWebSocketResponse | None = None
    try:
        async with (
            asyncio.timeout(timeout_s),
            aiohttp.ClientSession() as session,
        ):
            raw_ws = await session.ws_connect(url, heartbeat=None)
            try:
                result = await run_handshake_client(
                    raw_ws,
                    local_identity=ephemeral,
                    suite=NoiseCipherSuite.CHACHAPOLY,
                    psk_resolver=_sentinel_only,
                    expected_server_id=None,
                    timeout_s=timeout_s,
                )
                encrypted_ws = result.encrypted_ws
                server_id = str(result.peer_id)
                if not server_id:
                    raise HandshakeAbortedError("missing server_id")
                name = ""
                try:
                    async with asyncio.timeout(min(1.5, timeout_s)):
                        msg = await encrypted_ws.receive()
                    if msg.type is aiohttp.WSMsgType.TEXT:
                        payload = json.loads(msg.data)
                        if (
                            isinstance(payload, dict)
                            and payload.get("type") == "server/hello"
                            and isinstance(payload.get("payload"), dict)
                        ):
                            name = _clean_text(payload["payload"].get("name"))
                except (TimeoutError, ValueError, TypeError, HandshakeAbortedError):
                    name = ""
                return {"server_id": server_id, "url": url, "name": name}
            finally:
                # Never send client/hello so the server never registers a phantom client.
                if encrypted_ws is not None:
                    with contextlib.suppress(Exception):
                        await encrypted_ws.close()
                elif raw_ws is not None:
                    with contextlib.suppress(Exception):
                        await raw_ws.close()
    except (aiohttp.ClientError, HandshakeAbortedError, ValueError) as exc:
        raise RuntimeError("Sendspin probe failed") from exc


@dataclass
class _PairingTokenSession:
    """In-memory one-time Pairing PSK session scoped to one client connection."""

    request_id: str | None = field(default=None, repr=False)
    token: str | None = field(default=None, repr=False)
    psk_id: str | None = field(default=None, repr=False)
    expires_at: float | None = None
    expiry: asyncio.TimerHandle | None = None
    watcher: asyncio.Task[None] | None = None

    def clear(self, *, cancel_watcher: bool = True) -> None:
        if self.expiry is not None:
            self.expiry.cancel()
            self.expiry = None
        if cancel_watcher and self.watcher is not None:
            if self.watcher is not asyncio.current_task():
                self.watcher.cancel()
            self.watcher = None
        self.request_id = None
        self.token = None
        self.psk_id = None
        self.expires_at = None


class AioSendspinTransport:
    """Wraps one SendspinClient per speaker for client-initiated server sessions."""

    def __init__(self, db: Database, state_dir: Path | None = None) -> None:
        self._db = db
        self._state_dir = state_dir
        self._pairing_sessions: dict[str, _PairingTokenSession] = {}
        self._cleanup_tasks: set[asyncio.Task[None]] = set()
        self._clients: dict[str, Any] = {}
        self._connected_targets: dict[str, tuple[str, str]] = {}
        self._protocol_ids: dict[str, str] = {}
        self._paired: dict[str, bool] = {}
        self._paired_callbacks: dict[str, Callable[[bool], None]] = {}
        self._connect_locks: dict[str, asyncio.Lock] = {}

    def _schedule_cleanup(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._cleanup_tasks.add(task)
        task.add_done_callback(self._cleanup_tasks.discard)

    async def discover_servers(self, timeout_s: float = 2.5) -> list[dict[str, Any]]:
        return await discover_sendspin_servers(timeout_s=timeout_s)

    async def probe_server(self, url: str, timeout_s: float = 4.0) -> dict[str, str]:
        return await probe_sendspin_server(url, timeout_s=timeout_s)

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
        *,
        device_info: dict[str, str] | None = None,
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
            # Never leave a stale one-time Pairing PSK active after restart/reconnect.
            await pairing_store.clear_pairing_psk()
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
            raw_info = device_info if isinstance(device_info, dict) else {}
            manufacturer = (
                trim_utf8(clean_text(raw_info.get("manufacturer")), 64) or "Bluadio"
            )
            product_name = (
                trim_utf8(clean_text(raw_info.get("product_name")), 64) or "Bluadio"
            )
            sw_ver = trim_utf8(clean_text(raw_info.get("software_version")), 64)
            if not sw_ver:
                try:
                    sw_ver = trim_utf8(clean_text(pkg_version("bluadio")), 64)
                except PackageNotFoundError:
                    sw_ver = ""
            # Omit mac_address so multi-speaker proxies never collide or leak MACs.
            sendspin_device_info = DeviceInfo(
                product_name=product_name,
                manufacturer=manufacturer,
                software_version=sw_ver or None,
            )
            # Omit pairing_support so only PairMethod.PAIRING_PSK is advertised.
            # Music Assistant hides token entry if a PIN method is also advertised.
            client = SendspinClient(
                identity,
                client_name,
                [Roles.PLAYER, Roles.METADATA, Roles.CONTROLLER, Roles.ARTWORK],
                pairing_store=pairing_store,
                device_info=sendspin_device_info,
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
            disconnected_during_connect = False

            def disconnected(*args: Any) -> None:
                nonlocal disconnected_during_connect
                if self._clients.get(speaker_id) is client:
                    sess = self._pairing_sessions.pop(speaker_id, None)
                    if sess is not None:
                        sess.clear()
                    self._paired.pop(speaker_id, None)
                    self._paired_callbacks.pop(speaker_id, None)
                    with contextlib.suppress(RuntimeError):
                        self._schedule_cleanup(self._clear_store_psk(pairing_store))
                    if disc_cb:
                        disc_cb(*args)
                else:
                    disconnected_during_connect = True

            client.add_disconnect_listener(disconnected)
            try:
                await client.connect(server_url, expected_server_id=server_id)
                try:
                    rec = await pairing_store.record_by_server_id(server_id)
                except Exception:
                    paired_val: bool | None = None
                else:
                    paired_val = rec is not None
                if disconnected_during_connect:
                    raise RuntimeError("Sendspin client disconnected during connect")
            except BaseException:
                with contextlib.suppress(Exception):
                    await pairing_store.clear_pairing_psk()
                with contextlib.suppress(Exception):
                    await client.disconnect()
                raise
            self._clients[speaker_id] = client
            self._connected_targets[speaker_id] = (server_url, server_id)
            self._protocol_ids[speaker_id] = str(identity.peer_id)
            if type(paired_val) is bool:
                self._paired[speaker_id] = paired_val
            else:
                self._paired.pop(speaker_id, None)
            paired_cb = callbacks.get("pairing_changed")
            if callable(paired_cb):
                self._paired_callbacks[speaker_id] = paired_cb
            else:
                self._paired_callbacks.pop(speaker_id, None)

    def _set_paired(self, speaker_id: str, client: Any, value: bool) -> None:
        current = self._clients.get(speaker_id)
        if current is None or current is not client or not current.connected:
            return
        if self._paired.get(speaker_id) is value:
            return
        self._paired[speaker_id] = value
        if cb := self._paired_callbacks.get(speaker_id):
            cb(value)

    async def _clear_store_psk(
        self,
        store: Any,
        *,
        expected_psk_id: str | None = None,
    ) -> None:
        with contextlib.suppress(Exception):
            if expected_psk_id is not None:
                current = await store.pairing_psk()
                if current is None or current.psk_id != expected_psk_id:
                    return
            await store.clear_pairing_psk()

    async def pairing(self, speaker_id: str, action: str, request_id: str) -> dict:
        """Issue or manage a one-time Pairing PSK token for the connected server."""
        target = self.connected_server(speaker_id)
        client = self._clients.get(speaker_id)
        if target is None or client is None or not client.connected:
            return {"status": "disconnected"}
        active_client: Any = client
        paired = await active_client.pairing_store.record_by_server_id(target[1])
        if not active_client.connected or self._clients.get(speaker_id) is not client:
            return {"status": "disconnected"}
        assert active_client is not None
        sess = self._pairing_sessions.get(speaker_id)
        if paired is not None:
            if sess is not None:
                psk_id = sess.psk_id
                sess.clear()
                self._pairing_sessions.pop(speaker_id, None)
                await self._clear_store_psk(
                    active_client.pairing_store, expected_psk_id=psk_id
                )
            else:
                await self._clear_store_psk(active_client.pairing_store)
            if (
                not active_client.connected
                or self._clients.get(speaker_id) is not client
            ):
                return {"status": "disconnected"}
            self._set_paired(speaker_id, client, True)
            return {"status": "paired"}
        loop = asyncio.get_running_loop()
        if action == "start":
            if (
                sess is not None
                and sess.request_id == request_id
                and sess.token is not None
                and sess.expires_at is not None
                and sess.expires_at > loop.time()
            ):
                return {
                    "status": "token",
                    "token": sess.token,
                    "expires_in": max(1, int(sess.expires_at - loop.time())),
                }
            if sess is not None:
                old_psk_id = sess.psk_id
                sess.clear()
                self._pairing_sessions.pop(speaker_id, None)
                await self._clear_store_psk(
                    active_client.pairing_store, expected_psk_id=old_psk_id
                )
            psk = generate_psk()
            psk_id = psk_id_for(psk)
            await active_client.pairing_store.set_pairing_psk(
                PairingPsk(psk_id=psk_id, psk=psk)
            )
            if (
                not active_client.connected
                or self._clients.get(speaker_id) is not client
            ):
                await self._clear_store_psk(
                    active_client.pairing_store, expected_psk_id=psk_id
                )
                return {"status": "disconnected"}
            token = encode_psk_token(
                PSKPairingToken(
                    client_id=str(active_client.identity.peer_id),
                    pairing_psk=psk,
                )
            )
            new_sess = _PairingTokenSession(
                request_id=request_id,
                token=token,
                psk_id=psk_id,
                expires_at=loop.time() + PAIRING_TOKEN_SECONDS,
            )
            self._pairing_sessions[speaker_id] = new_sess

            async def _expire_session() -> None:
                if self._pairing_sessions.get(speaker_id) is not new_sess:
                    return
                if new_sess.psk_id != psk_id:
                    return
                new_sess.clear()
                self._pairing_sessions.pop(speaker_id, None)
                await self._clear_store_psk(
                    active_client.pairing_store, expected_psk_id=psk_id
                )

            def _on_expire() -> None:
                if self._pairing_sessions.get(speaker_id) is not new_sess:
                    return
                self._schedule_cleanup(_expire_session())

            async def _watch_paired() -> None:
                try:
                    while (
                        self._pairing_sessions.get(speaker_id) is new_sess
                        and active_client.connected
                        and self._clients.get(speaker_id) is client
                    ):
                        await asyncio.sleep(_PAIRING_POLL_SECONDS)
                        if self._pairing_sessions.get(speaker_id) is not new_sess:
                            return
                        rec = await active_client.pairing_store.record_by_server_id(
                            target[1]
                        )
                        if rec is not None:
                            if self._pairing_sessions.get(speaker_id) is new_sess:
                                new_sess.clear(cancel_watcher=False)
                                self._pairing_sessions.pop(speaker_id, None)
                            await self._clear_store_psk(
                                active_client.pairing_store, expected_psk_id=psk_id
                            )
                            self._set_paired(speaker_id, client, True)
                            return
                except asyncio.CancelledError:
                    raise
                except Exception:
                    return

            new_sess.expiry = loop.call_later(PAIRING_TOKEN_SECONDS, _on_expire)
            new_sess.watcher = asyncio.create_task(_watch_paired())
            return {
                "status": "token",
                "token": token,
                "expires_in": PAIRING_TOKEN_SECONDS,
            }
        if sess is None or request_id != sess.request_id or sess.token is None:
            return {"status": "expired"}
        if action == "cancel":
            psk_id = sess.psk_id
            sess.clear()
            self._pairing_sessions.pop(speaker_id, None)
            await self._clear_store_psk(
                active_client.pairing_store, expected_psk_id=psk_id
            )
            return {"status": "cancelled"}
        if sess.expires_at is None or sess.expires_at <= loop.time():
            psk_id = sess.psk_id
            sess.clear()
            self._pairing_sessions.pop(speaker_id, None)
            await self._clear_store_psk(
                active_client.pairing_store, expected_psk_id=psk_id
            )
            return {"status": "expired"}
        return {
            "status": "token",
            "token": sess.token,
            "expires_in": max(0, int(sess.expires_at - loop.time())),
        }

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

    def is_paired(self, speaker_id: str) -> bool | None:
        if not self.is_connected(speaker_id):
            return None
        return self._paired.get(speaker_id)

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
        sess = self._pairing_sessions.pop(speaker_id, None)
        psk_id = sess.psk_id if sess is not None else None
        if sess is not None:
            sess.clear()
        client = self._clients.get(speaker_id)
        if client is None:
            self._connected_targets.pop(speaker_id, None)
            self._paired.pop(speaker_id, None)
            self._paired_callbacks.pop(speaker_id, None)
            return
        pairing_store = getattr(client, "pairing_store", None)
        if pairing_store is not None:
            await self._clear_store_psk(pairing_store, expected_psk_id=psk_id)
        await client.disconnect()
        if client.connected:
            raise RuntimeError("Sendspin client remained connected after disconnect")
        self._clients.pop(speaker_id, None)
        self._connected_targets.pop(speaker_id, None)
        self._paired.pop(speaker_id, None)
        self._paired_callbacks.pop(speaker_id, None)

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
