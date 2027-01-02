"""Sendspin automatic switching coordinator for the Bluadio proxy service.

Enforces:
- Default OFF; never auto-enables on startup or update.
- Approved server URL + server_id only; persistent opaque UUID client_id per speaker.
- Idle server connections hold zero playback leases.
- First-frame timestamp lead-time gate and bounded pre-approval memory buffer.
- Conditional handoff protection for paused playback, announcements and capture.
- Individual volume/mute control with echo suppression and group-bound transport.
- Privacy: secrets, server URLs, pairing PSKs, MAC addresses, and track metadata are
  excluded from logs and diagnostics.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import math
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from functools import lru_cache
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as pkg_version
from typing import Any, cast
from uuid import uuid4

from aiohttp import web
from yarl import URL

from .device_info import clean_text, trim_utf8
from .ledger import Fault, require, uuid
from .runtime import (
    Database,
    SendspinOutputStream,
    SendspinTransportBackend,
)

MAX_PREBUFFER_BYTES = 4 * 1024 * 1024  # 4 MiB
MAX_PREBUFFER_SECONDS = 5.0
MAX_ACTIVE_BUFFER_BYTES = 4 * 1024 * 1024  # 4 MiB
MAX_ACTIVE_BUFFER_SECONDS = 6.0
MAX_LATE_FRAME_MS = 50.0
PCM_WRITE_AHEAD_MS = 150.0
OUTPUT_TIMEOUT_S = 10.0
STATE_REPORT_TIMEOUT_S = 2.0
CLOCK_RECHECK_S = 0.05
MAX_CLOCK_WAIT_S = MAX_ACTIVE_BUFFER_SECONDS
MIN_IDLE_LEAD_MS = 150.0
MIN_PREEMPT_LEAD_MS = 600.0
MIN_LINK_VERIFY_LEAD_MS = 50.0
APPROVAL_TIMEOUT_S = 4.0
DEFAULT_OUTPUT_DELAY_MS = 50.0
PIPEWIRE_BASE_DELAY_MS = 25.0
WIRED_OUTPUT_DELAY_MS = 25.0
MAX_OUTPUT_DELAY_MS = 2000.0
MIN_REQUIRED_LEAD_TIME_MS = 800.0
BLUETOOTH_LINK_BUDGET_MS = 1800.0
MAX_REQUIRED_LEAD_TIME_MS = 3000.0
ECHO_SUPPRESS_WINDOW_S = 2.0
MAX_ARTWORK_BYTES = 1024 * 1024
RECONNECT_BASE_S = 1.0
RECONNECT_MAX_S = 60.0


def _detect_image_type(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"BM"):
        return "image/bmp"
    return None


GROUP_COMMANDS = (
    "play",
    "pause",
    "stop",
    "next",
    "previous",
    "seek",
    "seek_relative",
    "repeat_off",
    "repeat_one",
    "repeat_all",
    "shuffle",
    "unshuffle",
)


def validate_server_url(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or any(ch.isspace() or ord(ch) < 32 for ch in value)
        or "#" in value
    ):
        raise Fault("invalid_argument", 422)
    url = URL(value)
    if (
        url.scheme not in ("ws", "wss")
        or not url.host
        or url.user is not None
        or url.password is not None
    ):
        raise Fault("invalid_argument", 422)
    return str(url)


def _validate_speaker_cfg(raw: object) -> dict:
    if not isinstance(raw, dict):
        raise Fault("invalid_argument", 422)
    enabled = raw.get("enabled", False)
    require(type(enabled) is bool)
    route_id = raw.get("route_id")
    if enabled:
        require(isinstance(route_id, str))
        assert isinstance(route_id, str)
        uuid(route_id)
    elif route_id is not None:
        require(isinstance(route_id, str))
        assert isinstance(route_id, str)
        uuid(route_id)
    allow_ha = raw.get("allow_ha_preempt_sendspin", False)
    allow_ss = raw.get("allow_sendspin_preempt_ha", False)
    require(type(allow_ha) is bool and type(allow_ss) is bool)
    return {
        "enabled": enabled,
        "route_id": route_id,
        "allow_ha_preempt_sendspin": allow_ha,
        "allow_sendspin_preempt_ha": allow_ss,
    }


@dataclass
class _SpeakerSession:
    speaker_id: str
    client_id: str
    state: str = "idle"  # idle | awaiting_approval | starting | playing | draining
    stream_generation: int = 0
    connection_epoch: str = field(default_factory=lambda: str(uuid4()))
    connected_to_server: bool = False
    available_reported: bool | None = None
    report_rejection: bool = False
    availability_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    audio_format: dict | None = None
    prebuffer: deque[tuple[int, bytes, dict]] = field(default_factory=deque)
    prebuffer_bytes: int = 0
    prebuffer_started_at: float | None = None
    pending_request: dict | None = None
    active_lease: dict | None = None
    output: SendspinOutputStream | None = None
    group_id: str | None = None
    group_scope: str = "unknown"  # single | group | unknown
    server_playback_state: str | None = None
    controller_active: bool = False
    supported_commands: list[str] = field(default_factory=list)
    metadata: dict | None = None
    artwork_bytes: bytes | None = field(default=None, repr=False)
    artwork_content_type: str | None = None
    artwork_hash: str | None = None
    volume: float = 0.5  # PCM gain remains fixed while the device axis is selected.
    device_epoch: str | None = None
    device_level: float | None = None
    level_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    report_task: asyncio.Task | None = None
    report_dirty: bool = False
    remote_volume_task: asyncio.Task | None = None
    pending_level: float | None = None
    volume_revision: int = 0
    mute_revision: int = 0

    muted: bool = False
    last_sent_volume: int | None = None
    last_sent_volume_until: float = 0.0
    last_sent_muted: bool | None = None
    last_sent_muted_until: float = 0.0
    startup_ms: float | None = None
    startup_route: str | None = None
    start_requested_at: float | None = None
    group_stopped: bool = False
    reported_lead_time_ms: float | None = None
    announcing: bool = False
    announce_task: asyncio.Task | None = None
    announce_epoch: int = 0
    failure_reason: str | None = None
    draining_until_end: bool = False
    writer_task: asyncio.Task | None = None
    active_buffer: deque[tuple[int, int, bytes]] = field(default_factory=deque)
    active_buffer_bytes: int = 0
    active_buffer_event: asyncio.Event = field(default_factory=asyncio.Event)
    active_buffer_closed: bool = False
    ending: bool = False
    latest_output_ts: int | None = None
    write_timeout: asyncio.Timeout | None = None
    pending_output_clear_epoch: int = 0
    applied_output_clear_epoch: int = 0
    protocol_client_id: str | None = None
    paired: bool | None = None
    connected_server_url: str | None = None
    connected_server_id: str | None = None
    connected_route_id: str | None = None
    dropped_late_frames: int = 0
    last_error: dict | None = None
    reconnect_at: float = 0.0
    reconnect_backoff_s: float = RECONNECT_BASE_S

    @property
    def reported_volume(self) -> float:
        return self.volume if self.device_level is None else self.device_level

    @asynccontextmanager
    async def output_operation(self) -> AsyncIterator[None]:
        """Bound writes and EOF waits, allowing a newer clear to interrupt either."""
        deadline = asyncio.timeout(OUTPUT_TIMEOUT_S)
        try:
            async with deadline:
                self.write_timeout = deadline
                yield
        except TimeoutError:
            if (
                not deadline.expired()
                or self.pending_output_clear_epoch == self.applied_output_clear_epoch
            ):
                raise
        finally:
            self.write_timeout = None

    def invalidate_announcement(self) -> None:
        """Invalidate delayed requests too, even when a clear keeps the same lease."""
        self.announce_epoch += 1
        task = self.announce_task
        if task is not None and not task.done() and not task.cancelling():
            task.cancel()

    def request_output_clear(self) -> None:
        self.pending_output_clear_epoch += 1
        self.latest_output_ts = None
        self.active_buffer_event.set()
        # Interrupt blocked stdin.drain without cancelling the lease writer.
        if self.write_timeout is not None and not self.write_timeout.expired():
            self.write_timeout.reschedule(asyncio.get_running_loop().time())


@lru_cache(maxsize=1)
def _bluadio_sw_version() -> str:
    try:
        return trim_utf8(clean_text(pkg_version("bluadio")), 64)
    except PackageNotFoundError:
        return ""


class SendspinManager:
    """Coordinates optional Sendspin playback on the Bluadio proxy."""

    def __init__(
        self,
        db: Database,
        clock: Callable[[], float],
        *,
        transport: SendspinTransportBackend | None,
        output_factory: Callable[[], SendspinOutputStream] | None,
        proxy_provider: Callable[[], Any],
        has_subscribers: Callable[[], bool],
        is_maintenance: Callable[[], bool],
        has_session: Callable[[], bool] | None = None,
        audio_input_busy: Callable[[str], bool] | None = None,
        output_delay: Callable[[str, str], dict | None] | None = None,
        audio_provider: Callable[[], Any] | None = None,
        epoch: str = "",
    ) -> None:
        self._db = db
        self._clock = clock
        self._transport = transport
        self._output_factory = output_factory
        self._proxy_provider = proxy_provider
        self._output_delay = output_delay
        self._audio_provider = audio_provider
        self._has_subscribers = has_subscribers
        self._has_session = has_session or (lambda: True)
        self._is_maintenance = is_maintenance
        self._audio_input_busy = audio_input_busy
        self._epoch = epoch or str(uuid4())
        self._enabled = False
        self._server: dict | None = None
        self._speakers_cfg: dict[str, dict] = {}
        self._config_revision: str | None = None
        self._requested_revision: str | None = None
        self._requested_config: dict | None = None
        self._pending_teardown: set[str] = set()
        self._config_status: str = "applied"
        self._config_lock = asyncio.Lock()
        self._revoked: bool = False
        self._connect_epoch: int = 0
        self._sessions: dict[str, _SpeakerSession] = {}
        self._clients: set[web.WebSocketResponse] = set()
        self._queues: dict[web.WebSocketResponse, asyncio.Queue] = {}
        self._seq = 1
        self._stream_tasks: dict[str, asyncio.Task] = {}
        self._reconnect_tasks: dict[str, asyncio.Task] = {}
        self._inflight_connects: dict[str, asyncio.Task] = {}
        self._teardown_tasks: dict[str, asyncio.Task] = {}
        self._load_config()

    def _load_config(self) -> None:
        enabled, body = self._db.sendspin_config()
        self._enabled = bool(enabled)
        server = body.get("server")
        if isinstance(server, dict) and server.get("url") and server.get("server_id"):
            self._server = {
                "url": str(server["url"]),
                "server_id": str(server["server_id"]),
            }
        else:
            self._server = None
        raw_speakers = body.get("speakers", {})
        self._speakers_cfg = {}
        rev = body.get("config_revision")
        self._config_revision = rev if isinstance(rev, str) and rev else None
        if "requested_revision" in body:
            req_rev = body.get("requested_revision")
            self._requested_revision = (
                req_rev if isinstance(req_rev, str) and req_rev else None
            )
        else:
            self._requested_revision = self._config_revision
        status = body.get("config_status")
        self._config_status = (
            status
            if status in ("applied", "applying", "draining", "failed")
            else "applied"
        )
        req_cfg = body.get("requested_config")
        self._requested_config = dict(req_cfg) if isinstance(req_cfg, dict) else None
        raw_pending = body.get("pending_teardown")
        self._pending_teardown = (
            {str(s) for s in raw_pending if isinstance(s, str)}
            if isinstance(raw_pending, list)
            else set()
        )
        if isinstance(raw_speakers, dict):
            for sid, cfg in raw_speakers.items():
                if isinstance(sid, str) and isinstance(cfg, dict):
                    self._speakers_cfg[sid] = {
                        "enabled": bool(cfg.get("enabled", False)),
                        "route_id": cfg.get("route_id"),
                        "allow_ha_preempt_sendspin": bool(
                            cfg.get("allow_ha_preempt_sendspin", False)
                        ),
                        "allow_sendspin_preempt_ha": bool(
                            cfg.get("allow_sendspin_preempt_ha", False)
                        ),
                    }

    def _save_config(self) -> None:
        self._db.save_sendspin_config(
            self._enabled,
            {
                "server": self._server,
                "speakers": self._speakers_cfg,
                "config_revision": self._config_revision,
                "requested_revision": self._requested_revision,
                "config_status": self._config_status,
                "requested_config": self._requested_config,
                "pending_teardown": sorted(self._pending_teardown),
            },
        )

    def _session(self, sid: str) -> _SpeakerSession:
        sess = self._sessions.get(sid)
        if sess is None:
            sess = _SpeakerSession(
                speaker_id=sid,
                client_id=self._db.sendspin_client_id(sid),
            )
            self._sessions[sid] = sess
        return sess

    def _route_for(self, sid: str) -> tuple[dict, str] | None:
        row = self._db.db.execute(
            "SELECT body, address FROM routes WHERE sid=?", (sid,)
        ).fetchone()
        if not row:
            return None
        return json.loads(row[0]), str(row[1])

    def _active_lease_for(self, sid: str) -> dict | None:
        proxy = self._proxy_provider()
        if proxy is None:
            return None
        book = getattr(proxy, "book", None)
        if book is None:
            return None
        for lease in book.live():
            if lease.get("speaker_id") == sid:
                return lease
        return None

    def can_local_announce(self) -> bool:
        if self._audio_provider is None:
            return False
        audio = self._audio_provider()
        return (
            audio is not None
            and callable(getattr(audio, "play_overlay", None))
            and bool(getattr(audio, "can_overlay", True))
        )

    def is_announcing(self, sid: str) -> bool:
        sess = self._sessions.get(sid)
        return bool(sess is not None and sess.announcing)

    def get_artwork(self, sid: str) -> tuple[bytes, str] | None:
        sess = self._sessions.get(sid)
        if (
            sess is None
            or not sess.artwork_bytes
            or not sess.artwork_content_type
            or not sess.artwork_hash
        ):
            return None
        return sess.artwork_bytes, sess.artwork_content_type

    def _clear_artwork(self, sess: _SpeakerSession) -> bool:
        had = sess.artwork_hash is not None or sess.artwork_bytes is not None
        sess.artwork_bytes = None
        sess.artwork_content_type = None
        sess.artwork_hash = None
        return had

    def _measure_output_delay(self, sid: str) -> tuple[float, str]:
        sess = self._sessions.get(sid)
        found = self._route_for(sid)
        if found is not None:
            route, address = found
            adapter_id = str(route.get("adapter_id", ""))
            if adapter_id.startswith("pw-"):
                if sess is not None and sess.output is not None:
                    raw_out = sess.output.output_delay_ms()
                    if (
                        isinstance(raw_out, (int, float))
                        and not isinstance(raw_out, bool)
                        and math.isfinite(raw_out)
                        and 10.0 <= float(raw_out) <= 200.0
                    ):
                        return float(raw_out), "pipewire_estimated"
                return WIRED_OUTPUT_DELAY_MS, "pipewire_estimated"
            if self._output_delay is not None:
                info = self._output_delay(adapter_id, address)
                if isinstance(info, dict) and info.get("reporting") == "available":
                    raw = info.get("current_ms")
                    if (
                        isinstance(raw, (int, float))
                        and not isinstance(raw, bool)
                        and math.isfinite(raw)
                        and 0.0 <= float(raw) <= MAX_OUTPUT_DELAY_MS
                    ):
                        total = min(
                            MAX_OUTPUT_DELAY_MS,
                            round(PIPEWIRE_BASE_DELAY_MS + float(raw), 1),
                        )
                        return total, "a2dp_reported"
        if sess is not None and sess.output is not None:
            raw_out = sess.output.output_delay_ms()
            if (
                isinstance(raw_out, (int, float))
                and not isinstance(raw_out, bool)
                and math.isfinite(raw_out)
                and 0.0 <= float(raw_out) <= MAX_OUTPUT_DELAY_MS
            ):
                return float(raw_out), "default_fallback"
        return DEFAULT_OUTPUT_DELAY_MS, "default_fallback"

    def _output_delay_ms(self, sess: _SpeakerSession) -> float:
        return self._measure_output_delay(sess.speaker_id)[0]

    def _sync_lead_time(self, sid: str) -> None:
        if self._transport is None:
            return
        sess = self._sessions.get(sid)
        if sess is None or not sess.connected_to_server:
            return
        setter = getattr(self._transport, "set_required_lead_time_ms", None)
        if not callable(setter):
            return
        delay_ms, source = self._measure_output_delay(sid)
        route = self._speakers_cfg.get(sid, {}).get("route_id")
        if source == "pipewire_estimated":
            budget = 750.0
        elif sess.startup_route == route and sess.startup_ms is not None:
            budget = sess.startup_ms + 350.0
        else:
            budget = BLUETOOTH_LINK_BUDGET_MS + 750.0
        target = max(
            MIN_REQUIRED_LEAD_TIME_MS,
            min(MAX_REQUIRED_LEAD_TIME_MS, round(budget + delay_ms, 1)),
        )
        if (
            sess.reported_lead_time_ms is None
            or abs(target - sess.reported_lead_time_ms) >= 5.0
        ):
            if setter(sid, target) is not False:
                sess.reported_lead_time_ms = target

    def _pending_disables_or_changes_speaker(self, sid: str) -> bool:
        if sid in self._pending_teardown:
            return True
        if self._requested_config is None:
            return self._config_status != "applied"
        req = self._requested_config
        if not req.get("enabled"):
            return True
        if req.get("server") != self._server:
            return True
        req_speakers = req.get("speakers")
        if not isinstance(req_speakers, dict):
            return True
        req_spk = req_speakers.get(sid)
        if not isinstance(req_spk, dict) or not req_spk.get("enabled"):
            return True
        cur_spk = self._speakers_cfg.get(sid) or {}
        if req_spk.get("route_id") != cur_spk.get("route_id"):
            return True
        return False

    def _can_connect_speaker(self, sid: str) -> bool:
        if self._revoked or not self._has_session():
            return False
        if not self._transport or not self._enabled or not self._server:
            return False
        if self._pending_disables_or_changes_speaker(sid):
            return False
        cfg = self._speakers_cfg.get(sid)
        if not cfg or not cfg.get("enabled"):
            return False
        found = self._route_for(sid)
        if not found or found[0].get("route_id") != cfg.get("route_id"):
            return False
        return True

    def _compute_ready(self, sid: str) -> tuple[bool, str | None]:
        if (
            self._revoked
            or not self._has_session()
            or self._pending_disables_or_changes_speaker(sid)
        ):
            return False, "disabled"
        if not self._enabled or not self._server:
            return False, "disabled"
        cfg = self._speakers_cfg.get(sid)
        if not cfg or not cfg.get("enabled"):
            return False, "disabled"
        if not self._has_subscribers():
            return False, "no_controller"
        if self._is_maintenance():
            return False, "maintenance"
        found = self._route_for(sid)
        if not found:
            return False, "route_missing"
        route, address = found
        if cfg.get("route_id") != route.get("route_id"):
            return False, "route_mismatch"
        proxy = self._proxy_provider()
        if proxy is None:
            return False, "proxy_unavailable"
        adapter = route["adapter_id"]
        scans = getattr(proxy, "scans", None)
        if scans is None or adapter not in scans.available():
            return False, "adapter_unavailable"
        if adapter in getattr(proxy, "removing", set()) or adapter in getattr(
            proxy, "local", set()
        ):
            return False, "busy"
        if self._audio_input_busy and self._audio_input_busy(sid):
            return False, "busy"
        if not adapter.startswith("pw-"):
            linked = proxy.linked(adapter, address)
            if linked is not True:
                return False, "not_connected"
        return True, None

    def _compute_available(self, sid: str) -> bool:
        ready, _ = self._compute_ready(sid)
        if not ready:
            return False
        sess = self._session(sid)
        if sess.state == "draining" or sess.report_rejection:
            return False
        lease = self._active_lease_for(sid)
        if lease is None:
            # Check adapter capacity / other speaker using the same adapter.
            proxy = self._proxy_provider()
            found = self._route_for(sid)
            if not proxy or not found:
                return False
            adapter = found[0]["adapter_id"]
            if adapter in proxy.busy():
                return False
            return True
        if lease.get("purpose") != "playback":
            return False
        if lease.get("source") == "sendspin":
            return True
        # Active mpv lease: only report available when preemption is opted in & safe.
        cfg = self._speakers_cfg.get(sid, {})
        if not cfg.get("allow_sendspin_preempt_ha"):
            return False
        return self._mpv_preemptable(lease)

    def _mpv_preemptable(self, lease: dict) -> bool:
        proxy = self._proxy_provider()
        if proxy is None:
            return False
        lid = lease["lease_id"]
        sid = lease["speaker_id"]
        adapter = lease["adapter_id"]
        if lease.get("status") != "active":
            return False
        if lid in getattr(proxy, "finite_holds", {}):
            return False
        if getattr(proxy, "announcements", {}).get(lid):
            return False
        audio = getattr(getattr(proxy, "runtime", None), "audio", None)
        if audio and sid in getattr(audio, "overlays", {}):
            return False
        if self._audio_input_busy and self._audio_input_busy(sid):
            return False
        speaker_state = getattr(proxy, "speakers", {}).get(sid, {})
        if speaker_state.get("playback") == "paused":
            return False
        if not adapter.startswith("pw-"):
            found = self._route_for(sid)
            if not found or not found[0].get("keep_connected"):
                return False
            if speaker_state.get("connection") != "connected":
                return False
        return True

    def public_config(self) -> dict:
        """Return configuration with no secrets or pairing keys."""
        server = (
            {"server_id": self._server["server_id"], "configured": True}
            if self._server
            else None
        )
        return {
            "enabled": self._enabled,
            "server": server,
            "config_revision": self._config_revision,
            "requested_revision": self._requested_revision,
            "config_status": self._config_status,
            "speakers": {
                sid: {
                    "enabled": cfg["enabled"],
                    "route_id": cfg["route_id"],
                    "allow_ha_preempt_sendspin": cfg["allow_ha_preempt_sendspin"],
                    "allow_sendspin_preempt_ha": cfg["allow_sendspin_preempt_ha"],
                }
                for sid, cfg in self._speakers_cfg.items()
            },
        }

    def _public_speaker_state(self, sid: str) -> dict:
        cfg = self._speakers_cfg.get(sid, {})
        sess = self._session(sid)
        ready, reason = self._compute_ready(sid)
        lease = self._active_lease_for(sid)
        owner_source = (
            lease.get("source", "mpv")
            if lease and lease.get("purpose") == "playback"
            else None
        )
        pending = None
        if sess.pending_request is not None:
            pending = {
                k: sess.pending_request[k]
                for k in (
                    "request_id",
                    "speaker_id",
                    "route_id",
                    "adapter_id",
                    "device_key",
                    "server_id",
                    "stream_generation",
                    "connection_epoch",
                    "lead_time_ms",
                    "preempting",
                    "group_scope",
                )
            }
            pending["expires_in_s"] = max(
                0.0, round(sess.pending_request["deadline"] - self._clock(), 3)
            )
        delay_ms, delay_source = self._measure_output_delay(sid)
        return {
            "speaker_id": sid,
            "client_id": sess.client_id,
            "protocol_client_id": sess.protocol_client_id,
            "enabled": bool(cfg.get("enabled", False)),
            "route_id": cfg.get("route_id"),
            "connected_to_server": sess.connected_to_server,
            "paired": sess.paired,
            "ready": ready,
            "ready_reason": reason,
            "available": self._compute_available(sid),
            "state": sess.state,
            "stream_generation": sess.stream_generation,
            "connection_epoch": sess.connection_epoch,
            "lease_id": lease["lease_id"] if lease else None,
            "lease_generation": lease["generation"] if lease else None,
            "owner_source": owner_source,
            "group_id": sess.group_id,
            "group_scope": sess.group_scope,
            "server_playback_state": sess.server_playback_state,
            "controller_active": sess.controller_active,
            "supported_commands": list(sess.supported_commands),
            "metadata": dict(sess.metadata) if sess.metadata else None,
            "artwork_hash": sess.artwork_hash,
            "output_delay_ms": delay_ms,
            "output_delay_source": delay_source,
            "announcing": sess.announcing,
            "announce_epoch": sess.announce_epoch,
            "volume": sess.reported_volume,
            "pcm_volume": sess.volume,
            "volume_revision": sess.volume_revision,
            "mute_revision": sess.mute_revision,
            "muted": sess.muted,
            "failure_reason": sess.failure_reason,
            **({"last_error": dict(sess.last_error)} if sess.last_error else {}),
            "pending_request": pending,
        }

    def state(self) -> dict:
        sids = set(self._speakers_cfg) | set(self._sessions)
        return {
            "enabled": self._enabled,
            "server_id": self._server["server_id"] if self._server else None,
            "speakers": [self._public_speaker_state(sid) for sid in sorted(sids)],
        }

    def _emit(self, event_type: str, data: dict, speaker_id: str | None = None) -> None:
        if event_type == "sendspin.error" and speaker_id in self._sessions:
            assert speaker_id is not None
            error = {
                "at": time.time(),
                "code": data.get("error_code"),
                "operation": "sendspin",
            }
            self._sessions[speaker_id].last_error = error
            data = {**data, "last_error": error}
        self._seq += 1
        msg = {
            "epoch": self._epoch,
            "sequence": self._seq,
            "type": event_type,
            "data": data,
        }
        if speaker_id is not None:
            msg["speaker_id"] = speaker_id
        for ws, queue in tuple(self._queues.items()):
            if queue.full():
                del self._queues[ws]
                asyncio.create_task(ws.close(code=1013))
            else:
                queue.put_nowait(msg)

    @property
    def has_event_subscribers(self) -> bool:
        return bool(self._queues)

    def controller_changed(self) -> None:
        """Invalidate unapproved starts when either control channel disappears."""
        for sid, sess in tuple(self._sessions.items()):
            if not self._has_subscribers() and sess.state == "awaiting_approval":
                self._cancel_pending(sess)
            elif self._has_subscribers() and sess.failure_reason == "no_controller":
                sess.failure_reason = None
            if self.has_event_subscribers:
                self._emit(
                    "sendspin.state_changed",
                    self._public_speaker_state(sid),
                    speaker_id=sid,
                )

    async def handle_ws(
        self, request: web.Request, *, authorized: Callable[[], bool]
    ) -> web.StreamResponse:
        ws = web.WebSocketResponse(heartbeat=30, timeout=2)
        await ws.prepare(request)
        if not authorized():
            await ws.close(code=1008)
            return ws
        self._clients.add(ws)
        queue: asyncio.Queue = asyncio.Queue(128)
        self._queues[ws] = queue
        if len(self._queues) == 1 and self._has_subscribers():
            for sess in self._sessions.values():
                if sess.failure_reason == "no_controller":
                    sess.failure_reason = None
        # A private snapshot must not create a gap for existing subscribers.
        queue.put_nowait(
            {
                "epoch": self._epoch,
                "sequence": self._seq,
                "type": "sendspin.snapshot",
                "data": self.state(),
            }
        )
        sender = asyncio.create_task(self._send_loop(ws, queue))
        try:
            async for _ in ws:
                await ws.close(code=1008)
        finally:
            self._clients.discard(ws)
            self._queues.pop(ws, None)
            if not self._queues:
                self.controller_changed()
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
        return ws

    async def _send_loop(self, ws: web.WebSocketResponse, queue: asyncio.Queue) -> None:
        try:
            while True:
                await ws.send_json(await queue.get())
        except (ConnectionError, RuntimeError):
            await ws.close()

    async def apply_config(self, body: dict) -> dict:
        enabled = body.get("enabled", False)
        require(type(enabled) is bool)
        server_raw = body.get("server")
        new_server: dict | None = None
        if server_raw is not None:
            require(isinstance(server_raw, dict))
            url = validate_server_url(server_raw.get("url"))
            server_id = server_raw.get("server_id")
            require(
                isinstance(server_id, str)
                and 1 <= len(server_id) <= 256
                and not any(ord(c) < 32 for c in server_id)
            )
            new_server = {"url": url, "server_id": server_id}
        elif self._server is not None and body.get("keep_server", False):
            new_server = dict(self._server)
        if enabled and new_server is None:
            raise Fault("sendspin_unapproved", 422)
        speakers_raw = body.get("speakers", {})
        require(isinstance(speakers_raw, dict))
        new_speakers: dict[str, dict] = {}
        for sid, raw_cfg in speakers_raw.items():
            require(isinstance(sid, str))
            uuid(sid)
            new_speakers[sid] = _validate_speaker_cfg(raw_cfg)
        rev = body.get("config_revision")
        if rev is not None:
            require(
                isinstance(rev, str)
                and 1 <= len(rev) <= 128
                and not any(ord(c) < 32 for c in rev)
            )
            assert isinstance(rev, str)
        async with self._config_lock:
            to_teardown: set[str] = set(self._pending_teardown)
            all_sids = set(self._speakers_cfg) | set(self._sessions) | set(new_speakers)
            for sid in all_sids:
                sess = self._sessions.get(sid)
                is_conn = bool(
                    (sess is not None and sess.connected_to_server)
                    or (
                        self._transport is not None
                        and self._transport.is_connected(sid)
                    )
                )
                target_spk = new_speakers.get(sid, {})
                prev_spk = self._speakers_cfg.get(sid, {})
                if (
                    not enabled
                    or not target_spk.get("enabled")
                    or target_spk.get("route_id") != prev_spk.get("route_id")
                    or new_server != self._server
                    or (
                        is_conn
                        and sess is not None
                        and (
                            sess.connected_server_url != (new_server or {}).get("url")
                            or sess.connected_server_id
                            != (new_server or {}).get("server_id")
                            or sess.connected_route_id != target_spk.get("route_id")
                        )
                    )
                ):
                    to_teardown.add(sid)

            # Phase 1: Persist requested transaction BEFORE mutating applied state.
            self._connect_epoch += 1
            self._requested_revision = rev
            self._requested_config = {
                "enabled": enabled,
                "server": new_server,
                "speakers": new_speakers,
            }
            self._pending_teardown.update(to_teardown)
            self._config_status = "draining" if self._pending_teardown else "applying"
            self._save_config()

            # Phase 2: Confirm teardown of every pending/affected speaker.
            teardown_failed = False
            for sid in sorted(list(self._pending_teardown)):
                try:
                    ok = await self._teardown_speaker(sid, release_lease=True)
                except Exception:
                    teardown_failed = True
                    ok = False
                if ok:
                    self._pending_teardown.discard(sid)
            if teardown_failed:
                self._config_status = "failed"
                self._save_config()
                self._emit("sendspin.state_changed", self.state())
                return self.public_config()
            if self._pending_teardown:
                self._config_status = "draining"
                self._save_config()
                self._emit("sendspin.state_changed", self.state())
                return self.public_config()

            # Phase 3: Apply target config & connect approved routes.
            self._config_status = "applying"
            self._enabled = enabled
            self._server = new_server
            self._speakers_cfg = new_speakers
            self._save_config()
            await self._sync_connections()

            # Phase 4: Verify no live connection targets a stale/unapproved server.
            for sid, sess in list(self._sessions.items()):
                if self._transport is None or not self._transport.is_connected(sid):
                    continue
                target_spk = self._speakers_cfg.get(sid, {})
                srv_getter = getattr(self._transport, "connected_server", None)
                actual_target = srv_getter(sid) if callable(srv_getter) else None
                expected_target = (
                    (self._server["url"], self._server["server_id"])
                    if self._server is not None
                    else None
                )
                if (
                    not self._enabled
                    or not target_spk.get("enabled")
                    or self._server is None
                    or sess.connected_server_url != self._server["url"]
                    or sess.connected_server_id != self._server["server_id"]
                    or (actual_target is not None and actual_target != expected_target)
                ):
                    self._pending_teardown.add(sid)
                    self._config_status = "failed"
                    self._save_config()
                    self._emit("sendspin.state_changed", self.state())
                    return self.public_config()

            # Phase 5: Commit applied revision.
            self._config_revision = rev
            self._requested_config = None
            self._config_status = "applied"
            self._save_config()
            self._emit("sendspin.state_changed", self.state())
            return self.public_config()

    def _pcm_byte_rate(self, audio_format: dict | None) -> int:
        if not isinstance(audio_format, dict):
            return 48000 * 2 * 2
        rate = int(audio_format.get("sample_rate") or 48000)
        channels = int(audio_format.get("channels") or 2)
        bit_depth = int(audio_format.get("bit_depth") or 16)
        return max(1, rate * channels * max(1, bit_depth // 8))

    def _remaining_lead_ms(
        self, sess: _SpeakerSession, server_timestamp_us: int
    ) -> float | None:
        if self._transport is None:
            return None
        play_time_us = self._transport.compute_play_time_us(
            sess.speaker_id, server_timestamp_us
        )
        if play_time_us is None:
            return None
        now_us = self._transport.now_us(sess.speaker_id)
        return (play_time_us - now_us) / 1000.0 - self._output_delay_ms(sess)

    def _is_stale_frame(self, sess: _SpeakerSession, server_timestamp_us: int) -> bool:
        remaining_ms = self._remaining_lead_ms(sess, server_timestamp_us)
        if remaining_ms is None:
            return False
        return remaining_ms < -MAX_LATE_FRAME_MS

    def _clear_active_buffer(
        self, sess: _SpeakerSession, from_timestamp_us: int | None = None
    ) -> None:
        if from_timestamp_us is None:
            sess.active_buffer.clear()
            sess.active_buffer_bytes = 0
        else:
            kept: deque[tuple[int, int, bytes]] = deque(
                item
                for item in sess.active_buffer
                if item[0] == sess.stream_generation and item[1] < from_timestamp_us
            )
            sess.active_buffer = kept
            sess.active_buffer_bytes = sum(len(item[2]) for item in kept)
        sess.active_buffer_event.set()

    def _trigger_active_overflow(self, sess: _SpeakerSession) -> None:
        sid = sess.speaker_id
        sess.failure_reason = "buffer_overflow"
        self._clear_active_buffer(sess, None)
        sess.active_buffer_closed = True
        sess.active_buffer_event.set()
        self._emit(
            "sendspin.error",
            {"speaker_id": sid, "error_code": "buffer_overflow"},
            speaker_id=sid,
        )
        proxy = self._proxy_provider()
        if proxy is not None and sess.active_lease is not None:
            proxy.release(sess.active_lease)

    def _speaker_device_info(self, sid: str, route: dict) -> dict[str, str]:
        speaker: dict[str, Any] = {}
        proxy = self._proxy_provider()
        if proxy is not None:
            getter = getattr(proxy, "speaker", None)
            if callable(getter):
                with suppress(Exception):
                    value = getter(sid)
                    if isinstance(value, dict):
                        speaker = value
        speaker_info = speaker.get("device_info")
        route_info = route.get("device_info")
        raw_info: dict[str, Any] = {
            **(route_info if isinstance(route_info, dict) else {}),
            **(speaker_info if isinstance(speaker_info, dict) else {}),
        }
        manufacturer = (
            trim_utf8(clean_text(raw_info.get("manufacturer")), 64) or "Bluadio"
        )
        fallback_product = (
            f"Bluadio {route['output_type']}"
            if route.get("output_type")
            else "Bluadio Speaker"
        )
        product_name = (
            trim_utf8(clean_text(raw_info.get("model")), 64)
            or trim_utf8(clean_text(route.get("device_name")), 64)
            or trim_utf8(clean_text(fallback_product), 64)
            or "Bluadio"
        )
        info: dict[str, str] = {
            "manufacturer": manufacturer,
            "product_name": product_name,
        }
        if sw_ver := _bluadio_sw_version():
            info["software_version"] = sw_ver
        return info

    async def _connect_speaker(self, sid: str) -> None:
        if not self._can_connect_speaker(sid):
            return
        assert self._transport is not None and self._server is not None
        cfg = self._speakers_cfg[sid]
        found = self._route_for(sid)
        assert found is not None
        sess = self._session(sid)
        if self._transport.is_connected(sid) or sid in self._inflight_connects:
            return
        connect_epoch = self._connect_epoch
        target_url = self._server["url"]
        target_server_id = self._server["server_id"]
        target_route_id = cfg.get("route_id")
        route = found[0]
        client_name = str(route.get("name") or "Bluadio Speaker")[:64]
        callbacks = self._build_callbacks(sid)
        accepts_info = (
            "device_info" in inspect.signature(self._transport.connect).parameters
        )
        connect_coro = (
            cast(Any, self._transport).connect(
                sid,
                sess.client_id,
                client_name,
                target_url,
                target_server_id,
                callbacks,
                device_info=self._speaker_device_info(sid, route),
            )
            if accepts_info
            else self._transport.connect(
                sid,
                sess.client_id,
                client_name,
                target_url,
                target_server_id,
                callbacks,
            )
        )
        task = asyncio.create_task(connect_coro)
        self._inflight_connects[sid] = task
        try:
            await task
        except asyncio.CancelledError:
            if not task.done():
                task.cancel()
                with suppress(Exception, asyncio.CancelledError):
                    await task
            if self._transport.is_connected(sid):
                disconnect_failed = False
                try:
                    await self._transport.disconnect(sid)
                except Exception:
                    disconnect_failed = True
                if disconnect_failed or self._transport.is_connected(sid):
                    self._pending_teardown.add(sid)
                    self._save_config()
            sess.connected_to_server = False
            sess.paired = None
            sess.connected_server_url = None
            sess.connected_server_id = None
            sess.connected_route_id = None
            raise
        except Exception:
            sess.connected_to_server = False
            sess.paired = None
            if self._can_connect_speaker(sid):
                sess.failure_reason = "server_connect_failed"
                sess.reconnect_at = self._clock() + sess.reconnect_backoff_s
                sess.reconnect_backoff_s = min(
                    sess.reconnect_backoff_s * 2, RECONNECT_MAX_S
                )
                self._emit(
                    "sendspin.error",
                    {"speaker_id": sid, "error_code": "server_connect_failed"},
                    speaker_id=sid,
                )
            return
        finally:
            if self._inflight_connects.get(sid) is task:
                self._inflight_connects.pop(sid, None)

        still_valid = (
            self._connect_epoch == connect_epoch
            and self._can_connect_speaker(sid)
            and self._server is not None
            and self._server["url"] == target_url
            and self._server["server_id"] == target_server_id
            and self._speakers_cfg.get(sid, {}).get("route_id") == target_route_id
        )
        if not still_valid:
            disconnect_failed = False
            try:
                await self._transport.disconnect(sid)
            except Exception:
                disconnect_failed = True
            if disconnect_failed or self._transport.is_connected(sid):
                self._pending_teardown.add(sid)
                self._save_config()
            sess.connected_to_server = False
            sess.paired = None
            sess.connected_server_url = None
            sess.connected_server_id = None
            sess.connected_route_id = None
            return

        sess.connected_to_server = True
        sess.connected_server_url = target_url
        sess.connected_server_id = target_server_id
        sess.connected_route_id = target_route_id
        paired_getter = getattr(self._transport, "is_paired", None)
        paired_val = paired_getter(sid) if callable(paired_getter) else None
        sess.paired = paired_val if type(paired_val) is bool else None
        getter = getattr(self._transport, "protocol_client_id", None)
        pid = getter(sid) if callable(getter) else None
        sess.protocol_client_id = pid if isinstance(pid, str) and pid else None
        sess.connection_epoch = str(uuid4())
        sess.volume_revision = sess.mute_revision = 0
        sess.report_rejection = False
        sess.available_reported = None
        sess.reported_lead_time_ms = None
        sess.reconnect_backoff_s = RECONNECT_BASE_S
        sess.reconnect_at = 0.0
        if sess.failure_reason in ("server_connect_failed", "server_disconnected"):
            sess.failure_reason = None
        self._sync_lead_time(sid)
        await self._push_availability(sid, force=True)
        self._emit(
            "sendspin.state_changed",
            self._public_speaker_state(sid),
            speaker_id=sid,
        )

    async def _reconnect_speaker(self, sid: str) -> None:
        try:
            await self._connect_speaker(sid)
        finally:
            self._reconnect_tasks.pop(sid, None)

    async def _sync_connections(self) -> None:
        for sid in list(self._speakers_cfg):
            if not self._can_connect_speaker(sid):
                continue
            await self._connect_speaker(sid)

    def _build_callbacks(self, sid: str) -> dict[str, Callable]:
        return {
            "stream_start": lambda fmt: self._on_stream_start(sid, fmt),
            "stream_clear": lambda ts: self._on_stream_clear(sid, ts),
            "stream_end": lambda roles: self._on_stream_end(sid, roles),
            "audio_chunk": lambda ts, payload, fmt: self._on_audio_chunk(
                sid, ts, payload, fmt
            ),
            "group_update": lambda data: self._on_group_update(sid, data),
            "metadata": lambda data: self._on_metadata(sid, data),
            "artwork": lambda ch, payload: self._on_artwork(sid, ch, payload),
            "artwork_clear": lambda: self._on_artwork_clear(sid),
            "controller_state": lambda data: self._on_controller_state(sid, data),
            "server_command": lambda data: self._on_server_command(sid, data),
            "pairing_changed": lambda paired: self._on_pairing_changed(sid, paired),
            "disconnect": lambda: self._on_disconnect(sid),
        }

    def _on_pairing_changed(self, sid: str, paired: bool) -> None:
        sess = self._sessions.get(sid)
        if sess is None or not sess.connected_to_server or type(paired) is not bool:
            return
        if sess.paired is paired:
            return
        sess.paired = paired
        self._emit(
            "sendspin.state_changed",
            self._public_speaker_state(sid),
            speaker_id=sid,
        )

    async def _push_availability(self, sid: str, *, force: bool = False) -> None:
        if not self._transport:
            return
        sess = self._session(sid)
        async with sess.availability_lock:
            if self._sessions.get(sid) is sess and sess.connected_to_server:
                await self._report_availability(sess, force)

    async def _report_availability(self, sess: _SpeakerSession, force: bool) -> None:
        assert self._transport is not None
        sid = sess.speaker_id
        epoch = sess.connection_epoch
        avail = self._compute_available(sid)
        if not force and not sess.report_rejection and sess.available_reported == avail:
            return
        vol_int = max(0, min(100, round(sess.reported_volume * 100)))
        try:
            async with asyncio.timeout(STATE_REPORT_TIMEOUT_S):
                await self._transport.send_player_state(
                    sid, available=avail, volume=vol_int, muted=sess.muted
                )
        except Exception:
            if epoch != sess.connection_epoch or not sess.connected_to_server:
                return
            sess.available_reported = None
            sess.failure_reason = "state_report_failed"
            self._emit(
                "sendspin.error",
                {"speaker_id": sid, "error_code": "state_report_failed"},
                speaker_id=sid,
            )
            return
        if epoch != sess.connection_epoch or not sess.connected_to_server:
            return
        sess.available_reported = avail
        recovered = sess.failure_reason == "state_report_failed"
        rejected = not avail and sess.report_rejection
        if rejected:
            sess.report_rejection = False
        if recovered:
            sess.failure_reason = None
        if recovered or rejected:
            self._emit(
                "sendspin.state_changed",
                self._public_speaker_state(sid),
                speaker_id=sid,
            )

    def _clear_prebuffer(self, sess: _SpeakerSession) -> None:
        sess.prebuffer.clear()
        sess.prebuffer_bytes = 0
        sess.prebuffer_started_at = None

    def _cancel_pending(self, sess: _SpeakerSession, reason: str | None = None) -> None:
        if reason in ("sendspin_request_expired", "sendspin_lead_time_insufficient"):
            sess.startup_ms = None
            self._sync_lead_time(sess.speaker_id)
        had = sess.pending_request is not None
        sess.pending_request = None
        self._clear_prebuffer(sess)
        if sess.state == "awaiting_approval":
            if reason and sess.connected_to_server and reason != "no_controller":
                sess.report_rejection = True
            sess.state = "idle"
        if reason:
            sess.failure_reason = reason
            if had or sess.active_lease is not None or reason != "server_disconnected":
                sess.last_error = {
                    "at": time.time(),
                    "code": reason
                    if reason
                    in {
                        "busy",
                        "preemption_blocked",
                        "no_controller",
                        "route_missing",
                        "sendspin_request_expired",
                        "sendspin_lead_time_insufficient",
                        "sendspin_not_ready",
                        "server_disconnected",
                        "buffer_overflow",
                    }
                    else "rejected",
                    "operation": "sendspin",
                }
        if had:
            self._emit(
                "sendspin.state_changed",
                self._public_speaker_state(sess.speaker_id),
                speaker_id=sess.speaker_id,
            )

    def _on_stream_start(self, sid: str, audio_format: dict) -> None:
        sess = self._session(sid)
        if sess.state == "draining" or sess.draining_until_end:
            return
        cfg = self._speakers_cfg.get(sid)
        if not self._enabled or not self._server or not cfg or not cfg.get("enabled"):
            return
        # A delayed unavailable report must never stop a newer stream.
        if sess.report_rejection:
            return
        sess.ending = False
        sess.group_stopped = False
        self._sync_lead_time(sid)
        # Already playing under a Sendspin lease: in-place format change, no preemption.
        if sess.state == "playing" and sess.active_lease is not None:
            sess.invalidate_announcement()
            sess.audio_format = {"codec": "pcm", **audio_format}
            sess.stream_generation += 1
            self._clear_active_buffer(sess, None)
            sess.request_output_clear()
            self._emit(
                "sendspin.state_changed",
                self._public_speaker_state(sid),
                speaker_id=sid,
            )
            return
        self._cancel_pending(sess)
        sess.stream_generation += 1
        sess.audio_format = {"codec": "pcm", **audio_format}
        sess.failure_reason = None
        sess.prebuffer_started_at = self._clock()
        sess.state = "awaiting_approval"

    def _on_stream_clear(self, sid: str, from_timestamp_us: int | None) -> None:
        sess = self._session(sid)
        if sess.state == "draining" or sess.draining_until_end:
            return
        pending = sess.pending_request
        invalidates_pending = False
        if from_timestamp_us is None:
            self._clear_prebuffer(sess)
            invalidates_pending = pending is not None
        elif sess.prebuffer or pending is not None:
            kept = deque(item for item in sess.prebuffer if item[0] < from_timestamp_us)
            sess.prebuffer = kept
            sess.prebuffer_bytes = sum(len(item[1]) for item in kept)
            if pending is not None:
                first_ts = pending.get("first_frame_ts_us")
                invalidates_pending = not kept or (
                    isinstance(first_ts, int) and from_timestamp_us <= first_ts
                )
        if sess.state == "playing":
            sess.invalidate_announcement()
            self._emit(
                "sendspin.state_changed",
                self._public_speaker_state(sid),
                speaker_id=sid,
            )
        if invalidates_pending:
            sess.pending_request = None
            sess.stream_generation += 1
            if sess.state == "awaiting_approval":
                sess.prebuffer_started_at = self._clock()
            self._emit(
                "sendspin.state_changed",
                self._public_speaker_state(sid),
                speaker_id=sid,
            )
        self._clear_active_buffer(sess, from_timestamp_us)
        if sess.state == "playing" and (
            from_timestamp_us is None
            or (
                sess.latest_output_ts is not None
                and sess.latest_output_ts >= from_timestamp_us
            )
        ):
            sess.request_output_clear()

    def _on_stream_end(self, sid: str, _roles: list[str] | None) -> None:
        sess = self._session(sid)
        sess.draining_until_end = False
        if sess.pending_request is not None or sess.state == "awaiting_approval":
            self._cancel_pending(sess)
            self._emit(
                "sendspin.stream_ended",
                {"speaker_id": sid, "stream_generation": sess.stream_generation},
                speaker_id=sid,
            )
            return
        if sess.active_lease is not None:
            if sess.state == "playing" and not sess.ending:
                sess.invalidate_announcement()
                sess.ending = True
                self._stop_ended_group(sess)
                sess.active_buffer_event.set()
        else:
            sess.state = "idle"
            sess.metadata = None
            self._clear_artwork(sess)

    def _on_audio_chunk(
        self, sid: str, server_timestamp_us: int, payload: bytes, audio_format: dict
    ) -> None:
        sess = self._session(sid)
        # Drop cross-arriving chunks while draining/yielding to mpv.
        if sess.state == "draining" or sess.draining_until_end:
            return
        if sess.audio_format and any(
            audio_format.get(key, default) != sess.audio_format.get(key, default)
            for key, default in (
                ("codec", "pcm"),
                ("sample_rate", 48000),
                ("channels", 2),
                ("bit_depth", 16),
            )
        ):
            return
        if sess.ending or not payload:
            return
        lead = self._remaining_lead_ms(sess, server_timestamp_us)
        too_early = lead is not None and lead > MAX_ACTIVE_BUFFER_SECONDS * 1000
        # Active Sendspin playback: bound by bytes & duration and reject stale frames.
        if sess.state == "playing" and sess.active_lease is not None:
            if sess.active_buffer_closed:
                return
            if lead is not None and lead < -MAX_LATE_FRAME_MS:
                sess.dropped_late_frames += 1
                return
            next_bytes = sess.active_buffer_bytes + len(payload)
            est_s = next_bytes / self._pcm_byte_rate(audio_format or sess.audio_format)
            span_s = (
                (server_timestamp_us - sess.active_buffer[0][1]) / 1_000_000.0
                if sess.active_buffer
                and server_timestamp_us >= sess.active_buffer[0][1]
                else 0.0
            )
            if (
                too_early
                or next_bytes > MAX_ACTIVE_BUFFER_BYTES
                or est_s > MAX_ACTIVE_BUFFER_SECONDS
                or span_s > MAX_ACTIVE_BUFFER_SECONDS
            ):
                self._trigger_active_overflow(sess)
                return
            sess.active_buffer.append(
                (sess.stream_generation, server_timestamp_us, payload)
            )
            sess.active_buffer_bytes = next_bytes
            sess.active_buffer_event.set()
            return
        if sess.state != "awaiting_approval":
            return
        now = self._clock()
        if (
            (
                sess.prebuffer_started_at is not None
                and now - sess.prebuffer_started_at > MAX_PREBUFFER_SECONDS
            )
            or too_early
            or (sess.prebuffer_bytes + len(payload) > MAX_PREBUFFER_BYTES)
        ):
            self._cancel_pending(sess, reason="buffer_overflow")
            self._emit(
                "sendspin.error",
                {"speaker_id": sid, "error_code": "buffer_overflow"},
                speaker_id=sid,
            )
            return
        if sess.pending_request is None:
            # First valid audio chunk: evaluate lead-time budget before requesting HA.
            ready, ready_reason = self._compute_ready(sid)
            if not ready or not self._transport or not self._server:
                self._cancel_pending(sess, reason=ready_reason or "sendspin_not_ready")
                return
            play_time_us = self._transport.compute_play_time_us(
                sid, server_timestamp_us
            )
            if play_time_us is None:
                self._cancel_pending(sess, reason="sendspin_lead_time_insufficient")
                self._emit(
                    "sendspin.error",
                    {
                        "speaker_id": sid,
                        "error_code": "sendspin_lead_time_insufficient",
                    },
                    speaker_id=sid,
                )
                return
            now_us = self._transport.now_us(sid)
            raw_lead_ms = (play_time_us - now_us) / 1000.0
            remaining_lead_ms = raw_lead_ms - self._output_delay_ms(sess)
            lease = self._active_lease_for(sid)
            preempting = bool(
                lease is not None
                and lease.get("purpose") == "playback"
                and lease.get("source", "mpv") == "mpv"
            )
            if lease is not None and not preempting:
                self._cancel_pending(sess, reason="busy")
                return
            if preempting:
                cfg = self._speakers_cfg.get(sid, {})
                assert lease is not None
                if not cfg.get(
                    "allow_sendspin_preempt_ha"
                ) or not self._mpv_preemptable(lease):
                    self._cancel_pending(sess, reason="preemption_blocked")
                    return
            required_lead = MIN_PREEMPT_LEAD_MS if preempting else MIN_IDLE_LEAD_MS
            if remaining_lead_ms < required_lead:
                self._cancel_pending(sess, reason="sendspin_lead_time_insufficient")
                self._emit(
                    "sendspin.error",
                    {
                        "speaker_id": sid,
                        "error_code": "sendspin_lead_time_insufficient",
                    },
                    speaker_id=sid,
                )
                return
            found = self._route_for(sid)
            if not found:
                self._cancel_pending(sess, reason="route_missing")
                return
            route = found[0]
            deadline_offset = min(APPROVAL_TIMEOUT_S, remaining_lead_ms / 1000.0)
            req_id = str(uuid4())
            sess.start_requested_at = now
            sess.pending_request = {
                "request_id": req_id,
                "speaker_id": sid,
                "route_id": route["route_id"],
                "adapter_id": route["adapter_id"],
                "device_key": route["device_key"],
                "server_id": self._server["server_id"],
                "stream_generation": sess.stream_generation,
                "connection_epoch": sess.connection_epoch,
                "lead_time_ms": round(remaining_lead_ms, 1),
                "deadline": now + deadline_offset,
                "preempting": preempting,
                "group_scope": sess.group_scope,
                "first_frame_ts_us": server_timestamp_us,
            }
            sess.prebuffer.append((server_timestamp_us, payload, dict(audio_format)))
            sess.prebuffer_bytes += len(payload)
            self._emit(
                "sendspin.start_requested",
                self._public_speaker_state(sid)["pending_request"],
                speaker_id=sid,
            )
            return
        sess.prebuffer.append((server_timestamp_us, payload, dict(audio_format)))
        sess.prebuffer_bytes += len(payload)

    def _stop_ended_group(self, sess: _SpeakerSession) -> None:
        # End alone drains a natural tail. A matching group stop cancels playout.
        if not (
            sess.group_stopped
            and sess.ending
            and sess.active_lease
            and sess.state == "playing"
        ):
            return
        proxy = self._proxy_provider()
        if not proxy or not proxy.book.valid(sess.active_lease["lease_id"]):
            return
        self._clear_active_buffer(sess, None)
        sess.active_buffer_closed = True
        proxy.release(sess.active_lease)
        self._emit(
            "sendspin.stream_ended",
            {
                "speaker_id": sess.speaker_id,
                "stream_generation": sess.stream_generation,
            },
            speaker_id=sess.speaker_id,
        )

    def _on_group_update(self, sid: str, data: dict) -> None:
        sess = self._session(sid)
        same_group = bool(sess.group_id and sess.group_id == data.get("group_id"))
        if not same_group or data.get("playback_state") == "playing":
            sess.group_stopped = False
        elif (
            data.get("playback_state") == "stopped"
            and sess.server_playback_state == "playing"
        ):
            sess.group_stopped = True
            self._stop_ended_group(sess)
        sess.group_id = data.get("group_id")
        scope = data.get("group_scope")
        sess.group_scope = scope if scope in ("single", "group") else "unknown"
        pb = data.get("playback_state")
        sess.server_playback_state = pb if isinstance(pb, str) else None
        if sess.server_playback_state == "stopped":
            sess.metadata = None
            self._clear_artwork(sess)
        self._emit(
            "sendspin.state_changed",
            self._public_speaker_state(sid),
            speaker_id=sid,
        )

    def _on_metadata(self, sid: str, data: dict | None) -> None:
        sess = self._session(sid)
        if data is None:
            sess.metadata = None
            self._clear_artwork(sess)
        else:
            sess.metadata = {
                "timestamp": data.get("timestamp"),
                "title": data.get("title"),
                "artist": data.get("artist"),
                "album": data.get("album"),
                "progress": dict(data["progress"])
                if isinstance(data.get("progress"), dict)
                else None,
            }
        self._emit(
            "sendspin.state_changed",
            self._public_speaker_state(sid),
            speaker_id=sid,
        )

    def _on_artwork(self, sid: str, channel: int, payload: bytes) -> None:
        if channel != 0:
            return
        sess = self._session(sid)
        if not payload:
            if self._clear_artwork(sess):
                self._emit(
                    "sendspin.state_changed",
                    self._public_speaker_state(sid),
                    speaker_id=sid,
                )
            return
        if (
            not isinstance(payload, (bytes, bytearray))
            or len(payload) > MAX_ARTWORK_BYTES
        ):
            return
        raw = bytes(payload)
        ctype = _detect_image_type(raw)
        if ctype is None:
            return
        digest = hashlib.sha256(raw).hexdigest()[:16]
        if digest == sess.artwork_hash and ctype == sess.artwork_content_type:
            return
        sess.artwork_bytes = raw
        sess.artwork_content_type = ctype
        sess.artwork_hash = digest
        self._emit(
            "sendspin.state_changed",
            self._public_speaker_state(sid),
            speaker_id=sid,
        )

    def _on_artwork_clear(self, sid: str) -> None:
        sess = self._session(sid)
        if self._clear_artwork(sess):
            self._emit(
                "sendspin.state_changed",
                self._public_speaker_state(sid),
                speaker_id=sid,
            )

    def _on_controller_state(self, sid: str, data: dict | None) -> None:
        sess = self._session(sid)
        if data is None:
            sess.controller_active = False
            sess.supported_commands = []
        else:
            sess.controller_active = bool(data.get("active", True))
            sess.supported_commands = [
                str(c) for c in (data.get("supported_commands") or [])
            ]
        self._emit(
            "sendspin.state_changed",
            self._public_speaker_state(sid),
            speaker_id=sid,
        )

    def _report_levels(self, sess: _SpeakerSession) -> None:
        """Coalesce slider bursts without losing the final volume or mute."""
        sess.report_dirty = True
        if sess.report_task and not sess.report_task.done():
            return

        async def report() -> None:
            while sess.report_dirty and sess.connected_to_server:
                sess.report_dirty = False
                await self._push_availability(sess.speaker_id, force=True)

        sess.report_task = asyncio.create_task(report())

    def _level_changed(self, sess: _SpeakerSession) -> None:
        sid = sess.speaker_id
        self._report_levels(sess)
        self._emit(
            "sendspin.state_changed", self._public_speaker_state(sid), speaker_id=sid
        )

    def _read_device_level(
        self, sess: _SpeakerSession, lease: dict, address: str
    ) -> None:
        proxy = self._proxy_provider()
        if not proxy or not proxy.device_volume_report:
            return
        report = proxy.device_volume_report(lease, address)
        level = report.get("volume")
        if (
            report.get("connection_epoch") == sess.device_epoch
            and report.get("volume_axis") == "device"
            and report.get("available")
            and type(level) in (float, int)
            and 0 <= level <= 1
            and level != sess.device_level
        ):
            sess.device_level = level
            self._level_changed(sess)

    async def _write_device_level(
        self, sess: _SpeakerSession, lease: dict, args: dict
    ) -> None:
        proxy = self._proxy_provider()
        route = self._route_for(sess.speaker_id)
        if (
            not proxy
            or not proxy.set_device_volume
            or not proxy.device_volume_report
            or not route
        ):
            raise Fault("volume_axis_locked", 409)
        lid = lease["lease_id"]
        epoch = args["connection_epoch"]
        address = route[1]
        generation = sess.stream_generation

        def valid() -> bool:
            return bool(
                sess.state == "playing"
                and sess.connected_to_server
                and not sess.draining_until_end
                and sess.stream_generation == generation
                and sess.active_lease
                and sess.active_lease["lease_id"] == lid
                and proxy.book.valid(lid)
                and route[0]["route_id"] == lease["route_id"]
                and sess.device_epoch in (None, epoch)
            )

        require(valid(), "volume_axis_locked", 409)
        await proxy.set_device_volume(lease, address, args, valid)
        require(valid(), "outcome_unknown", 409)
        proxy.device_volume_leases.add(lid)
        sess.device_epoch = epoch
        sess.last_sent_volume = None
        self._read_device_level(sess, lease, address)
        require(sess.device_level is not None, "outcome_unknown", 409)

    async def _server_device_volume(
        self, sess: _SpeakerSession, lease: dict, epoch: str
    ) -> None:
        while sess.pending_level is not None:
            async with sess.level_lock:
                level, sess.pending_level = sess.pending_level, None
                if sess.device_epoch != epoch or level is None:
                    return
                if round(sess.reported_volume * 100) == round(level * 100):
                    continue
                try:
                    await self._write_device_level(
                        sess, lease, {"volume": level, "connection_epoch": epoch}
                    )
                except Exception:
                    sess.pending_level = None
                    self._emit(
                        "sendspin.error",
                        {
                            "speaker_id": sess.speaker_id,
                            "error_code": "volume_axis_locked",
                        },
                        speaker_id=sess.speaker_id,
                    )
                self._report_levels(sess)

    def _on_server_command(self, sid: str, data: dict) -> None:
        sess = self._session(sid)
        cmd = data.get("command")
        if cmd == "volume":
            raw = data.get("volume")
            if (
                isinstance(raw, (int, float))
                and not isinstance(raw, bool)
                and 0 <= raw <= 100
            ):
                vol_int = int(round(raw))
                expected = sess.last_sent_volume
                until = sess.last_sent_volume_until
                sess.last_sent_volume = None
                sess.last_sent_volume_until = 0.0
                if expected == vol_int and self._clock() <= until:
                    return
                if vol_int == round(sess.reported_volume * 100) and not (
                    sess.remote_volume_task and not sess.remote_volume_task.done()
                ):
                    # Echoes must not quantize an AVRCP readback to a new target.
                    self._emit(
                        "sendspin.state_changed",
                        self._public_speaker_state(sid),
                        speaker_id=sid,
                    )
                    return
                level = round(vol_int / 100.0, 4)
                if sess.draining_until_end or not sess.connected_to_server:
                    return
                if sess.device_epoch and sess.active_lease:
                    sess.pending_level = level
                    if not sess.remote_volume_task or sess.remote_volume_task.done():
                        sess.remote_volume_task = asyncio.create_task(
                            self._server_device_volume(
                                sess, sess.active_lease, sess.device_epoch
                            )
                        )
                    return
                sess.volume_revision += 1
                sess.volume = level
                if sess.output is not None:
                    sess.volume = sess.output.set_volume(sess.volume)
                self._level_changed(sess)
        elif cmd == "mute":
            raw = data.get("mute")
            if type(raw) is bool:
                expected_muted = sess.last_sent_muted
                until = sess.last_sent_muted_until
                sess.last_sent_muted = None
                sess.last_sent_muted_until = 0.0
                if expected_muted is raw and self._clock() <= until:
                    return
                if raw == sess.muted:
                    return
                sess.mute_revision += 1
                if raw:
                    sess.invalidate_announcement()
                sess.muted = raw
                if sess.output is not None:
                    sess.muted = sess.output.set_mute(sess.muted)
                self._level_changed(sess)

    def _on_disconnect(self, sid: str) -> None:
        sess = self._session(sid)
        sess.connected_to_server = False
        sess.group_id = None
        sess.paired = None
        sess.pending_level = None
        sess.connected_server_url = None
        sess.connected_server_id = None
        sess.connected_route_id = None
        sess.available_reported = None
        sess.reported_lead_time_ms = None
        sess.last_sent_volume = None
        sess.last_sent_volume_until = 0.0
        sess.last_sent_muted = None
        sess.last_sent_muted_until = 0.0
        sess.metadata = None
        self._clear_artwork(sess)
        sess.server_playback_state = None
        sess.group_scope = "unknown"
        sess.controller_active = False
        sess.supported_commands = []
        sess.invalidate_announcement()
        if self._can_connect_speaker(sid):
            sess.reconnect_at = self._clock() + sess.reconnect_backoff_s
        self._cancel_pending(sess, reason="server_disconnected")
        if sess.active_lease is not None:
            proxy = self._proxy_provider()
            if proxy is not None:
                proxy.release(sess.active_lease)
        self._emit(
            "sendspin.state_changed",
            self._public_speaker_state(sid),
            speaker_id=sid,
        )

    def _check_pending_lead_time(self, sess: _SpeakerSession, pending: dict) -> None:
        first_ts = pending.get("first_frame_ts_us")
        if not isinstance(first_ts, int):
            return
        if not sess.prebuffer or sess.prebuffer[0][0] != first_ts:
            self._cancel_pending(sess, reason="sendspin_request_expired")
            raise Fault("sendspin_request_expired", 409)
        remaining_ms = self._remaining_lead_ms(sess, first_ts)
        if (
            remaining_ms is None
            or not MIN_LINK_VERIFY_LEAD_MS
            <= remaining_ms
            <= MAX_ACTIVE_BUFFER_SECONDS * 1000
        ):
            self._cancel_pending(sess, reason="sendspin_lead_time_insufficient")
            self._emit(
                "sendspin.error",
                {
                    "speaker_id": sess.speaker_id,
                    "error_code": "sendspin_lead_time_insufficient",
                },
                speaker_id=sess.speaker_id,
            )
            raise Fault("sendspin_lead_time_insufficient", 409)

    def validate_acquire(self, lease_body: dict) -> None:
        """Verify a Sendspin playback lease acquisition matches an active start request."""
        sid = lease_body.get("speaker_id")
        req_id = lease_body.get("source_request_id")
        require(
            isinstance(sid, str) and isinstance(req_id, str), "sendspin_unapproved", 409
        )
        assert isinstance(sid, str) and isinstance(req_id, str)
        ready, reason = self._compute_ready(sid)
        if not ready:
            raise Fault(reason or "sendspin_not_ready", 409)
        sess = self._session(sid)
        pending = sess.pending_request
        if not pending or pending["request_id"] != req_id:
            raise Fault("sendspin_request_expired", 409)
        if self._clock() >= pending["deadline"]:
            self._cancel_pending(sess, reason="sendspin_request_expired")
            raise Fault("sendspin_request_expired", 409)
        self._check_pending_lead_time(sess, pending)
        if (
            lease_body.get("route_id") != pending["route_id"]
            or lease_body.get("adapter_id") != pending["adapter_id"]
            or lease_body.get("device_key") != pending["device_key"]
        ):
            raise Fault("route_mismatch", 412)

    def check_handoff(
        self,
        lease: dict,
        target_source: str,
        target_request_id: str | None,
        group_id: str | None = None,
    ) -> None:
        """Validate source-specific preemption opt-in and protection invariants."""
        sid = lease["speaker_id"]
        cfg = self._speakers_cfg.get(sid)
        if not self._enabled or not cfg or not cfg.get("enabled"):
            raise Fault("preemption_blocked", 409)
        sess = self._session(sid)
        if sess.announcing:
            raise Fault("preemption_blocked", 409)
        if target_source == "mpv":
            if not cfg.get("allow_ha_preempt_sendspin"):
                raise Fault("preemption_blocked", 409)
            # A group handoff must identify the intended group even when
            # membership count is unknown. A solo receiver can hand off directly.
            if (group_id is not None or sess.group_scope != "single") and (
                not group_id or group_id != sess.group_id
            ):
                raise Fault("preemption_blocked", 409)
            # Only allow preempting explicitly playing output;
            # protect paused, stopped, or ambiguous states (group/update 'stopped'
            # cannot distinguish stopped from paused).
            if sess.server_playback_state != "playing":
                raise Fault("preemption_blocked", 409)
        else:
            if not cfg.get("allow_sendspin_preempt_ha"):
                raise Fault("preemption_blocked", 409)
            if not self._mpv_preemptable(lease):
                raise Fault("preemption_blocked", 409)
            if not target_request_id:
                raise Fault("sendspin_request_expired", 409)
            pending = sess.pending_request
            if not pending or pending["request_id"] != target_request_id:
                raise Fault("sendspin_request_expired", 409)
            if self._clock() >= pending["deadline"]:
                self._cancel_pending(sess, reason="sendspin_request_expired")
                raise Fault("sendspin_request_expired", 409)
            self._check_pending_lead_time(sess, pending)

    def playback_metrics(self, lease: dict) -> dict:
        """Measure queued PCM only, excluding output already sent to PipeWire."""
        sess = self._sessions.get(lease["speaker_id"])
        if (
            not sess
            or not sess.active_lease
            or any(
                sess.active_lease.get(k) != lease.get(k)
                for k in ("lease_id", "generation")
            )
        ):
            return {}
        return {
            "buffer_ms": round(
                sess.active_buffer_bytes * 1000 / self._pcm_byte_rate(sess.audio_format)
            ),
            "late_chunks": sess.dropped_late_frames,
        }

    def activate_lease(self, lease: dict, address: str) -> None:
        """Promote a pre-buffered Sendspin request to active PipeWire playback."""
        sid = lease["speaker_id"]
        sess = self._session(sid)
        sess.dropped_late_frames = 0
        sess.active_lease = lease
        sess.state = "playing"
        sess.draining_until_end = False
        sess.failure_reason = None
        buffered = list(sess.prebuffer)
        self._clear_prebuffer(sess)
        sess.pending_request = None
        sess.active_buffer.clear()
        sess.active_buffer_bytes = 0
        sess.active_buffer_closed = False
        sess.latest_output_ts = None
        sess.pending_output_clear_epoch = 0
        sess.applied_output_clear_epoch = 0
        sess.active_buffer_event = asyncio.Event()
        for ts, chunk, _fmt in buffered:
            if sess.active_buffer_bytes + len(chunk) <= MAX_ACTIVE_BUFFER_BYTES:
                sess.active_buffer.append((sess.stream_generation, ts, chunk))
                sess.active_buffer_bytes += len(chunk)
        if sess.active_buffer:
            sess.active_buffer_event.set()
        task = asyncio.create_task(self._play_loop(sess, lease, address))
        sess.writer_task = task
        self._emit(
            "sendspin.state_changed",
            self._public_speaker_state(sid),
            speaker_id=sid,
        )

    async def _play_loop(
        self, sess: _SpeakerSession, lease: dict, address: str
    ) -> None:
        proxy = self._proxy_provider()
        lid = lease["lease_id"]
        sid = lease["speaker_id"]
        adapter = lease["adapter_id"]

        def valid() -> bool:
            return (
                proxy is not None
                and proxy.book.valid(lid)
                and sess.active_lease is not None
                and sess.active_lease["lease_id"] == lid
            )

        def on_error(code: str) -> None:
            if code == "sendspin_lead_time_insufficient" and valid():
                sess.startup_ms = None
                self._sync_lead_time(sid)
            sess.failure_reason = code
            self._emit(
                "sendspin.error",
                {"speaker_id": sid, "error_code": code},
                speaker_id=sid,
            )
            if proxy is not None and valid():
                proxy.release(lease)

        output = self._output_factory() if self._output_factory else None
        sess.output = output
        active_format = sess.audio_format or {
            "sample_rate": 48000,
            "channels": 2,
            "bit_depth": 16,
        }
        try:
            if output is not None:
                output.set_volume(sess.volume)
                output.set_mute(sess.muted)
                await output.start(
                    adapter,
                    address,
                    active_format,
                    valid=valid,
                    on_error=on_error,
                )
                if valid() and sess.start_requested_at is not None:
                    # Measure HA approval plus verified output startup. Keep the
                    # cold-start budget until the first measurement for this route.
                    elapsed = max(0.0, (self._clock() - sess.start_requested_at) * 1000)
                    previous = (
                        sess.startup_ms
                        if sess.startup_route == lease["route_id"]
                        else None
                    )
                    sess.startup_route = lease["route_id"]
                    sess.startup_ms = max(elapsed, (previous or 0.0) * 0.8)
                    sess.start_requested_at = None
                    self._sync_lead_time(sid)
                if proxy is not None and valid():
                    proxy.speakers.setdefault(sid, {}).update(
                        playback="playing",
                        connection="connected",
                        volume=sess.volume,
                        muted=sess.muted,
                        lease_id=lid,
                        generation=lease["generation"],
                    )
                    proxy.emit("speaker.updated", proxy.speaker(sid))
            # Re-verify first frame deadline after PipeWire link verification.
            if valid() and sess.active_buffer:
                first_ts = sess.active_buffer[0][1]
                if self._is_stale_frame(sess, first_ts):
                    on_error("sendspin_lead_time_insufficient")
                    return
            next_pcm_us: int | None = None
            waiting_head = None
            wait_started = 0.0
            loop = asyncio.get_running_loop()
            while valid() and not sess.active_buffer_closed:
                if sess.applied_output_clear_epoch < sess.pending_output_clear_epoch:
                    next_pcm_us = None
                    target_clear = sess.pending_output_clear_epoch
                    if output is not None and valid():
                        next_format = sess.audio_format or active_format
                        if next_format != active_format:
                            await output.start(
                                adapter,
                                address,
                                next_format,
                                valid=valid,
                                on_error=on_error,
                            )
                            active_format = next_format
                        else:
                            await output.clear()
                    sess.applied_output_clear_epoch = target_clear
                    continue
                if not sess.active_buffer and sess.ending:
                    if output is not None and sess.latest_output_ts is not None:
                        async with sess.output_operation():
                            await output.finish()
                    if (
                        not valid()
                        or not sess.ending
                        or sess.pending_output_clear_epoch
                        != sess.applied_output_clear_epoch
                    ):
                        continue
                    if proxy is not None:
                        proxy.release(lease)
                    self._emit(
                        "sendspin.stream_ended",
                        {
                            "speaker_id": sid,
                            "stream_generation": sess.stream_generation,
                        },
                        speaker_id=sid,
                    )
                    return
                if not sess.active_buffer:
                    sess.active_buffer_event.clear()
                    if (
                        not sess.active_buffer
                        and not sess.active_buffer_closed
                        and sess.applied_output_clear_epoch
                        == sess.pending_output_clear_epoch
                    ):
                        await sess.active_buffer_event.wait()
                    continue
                # Anchor the first frame and every discontinuity to server time.
                # A continuous stream needs enough queued PCM for the next PipeWire
                # read even when an event-loop wakeup is late.
                # Recompute frequently because the server clock estimate can move.
                head = sess.active_buffer[0]
                if head is not waiting_head:
                    waiting_head = head
                    wait_started = loop.time()
                _, frame_ts, _ = head
                lead = self._remaining_lead_ms(sess, frame_ts)
                contiguous = (
                    next_pcm_us is not None and abs(frame_ts - next_pcm_us) <= 1000
                )
                ahead = PCM_WRITE_AHEAD_MS if contiguous else 0.0
                if (
                    lead is None
                    or lead > MAX_ACTIVE_BUFFER_SECONDS * 1000
                    or (lead > ahead and loop.time() - wait_started >= MAX_CLOCK_WAIT_S)
                ):
                    on_error("sendspin_lead_time_insufficient")
                    return
                if lead > ahead:
                    sess.active_buffer_event.clear()
                    try:
                        async with asyncio.timeout(
                            min((lead - ahead) / 1000, CLOCK_RECHECK_S)
                        ):
                            await sess.active_buffer_event.wait()
                    except TimeoutError:
                        pass
                    continue
                waiting_head = None
                frame_gen, frame_ts, chunk = sess.active_buffer.popleft()
                sess.active_buffer_bytes = max(0, sess.active_buffer_bytes - len(chunk))
                if frame_gen != sess.stream_generation:
                    continue
                if lead < -MAX_LATE_FRAME_MS:
                    sess.dropped_late_frames += 1
                    continue
                if output is not None and valid():
                    # Include writes already submitted but still waiting for drain.
                    if (
                        sess.latest_output_ts is None
                        or frame_ts > sess.latest_output_ts
                    ):
                        sess.latest_output_ts = frame_ts
                    async with sess.output_operation():
                        await output.write_pcm(chunk)
                        next_pcm_us = frame_ts + round(
                            len(chunk) * 1_000_000 / self._pcm_byte_rate(active_format)
                        )
        except asyncio.CancelledError:
            raise
        except Fault as exc:
            on_error(exc.code)
        except Exception:
            on_error("playback_failed")
        finally:
            if output is not None:
                confirmed = await output.stop()
                if confirmed and sess.output is output:
                    sess.output = None

    async def stop_lease(self, lease: dict) -> bool:
        """Stop Sendspin output and verify termination before lease release."""
        sid = lease["speaker_id"]
        sess = self._session(sid)
        if (
            sess.active_lease is None
            or sess.active_lease["lease_id"] != lease["lease_id"]
        ):
            return True
        sess.state = "draining"
        sess.draining_until_end = True
        sess.pending_level = None
        if sess.remote_volume_task and not sess.remote_volume_task.done():
            sess.remote_volume_task.cancel()
            await asyncio.gather(sess.remote_volume_task, return_exceptions=True)
        if sess.device_epoch:
            sess.device_epoch = None
            sess.device_level = None
        self._clear_prebuffer(sess)
        sess.active_buffer_closed = True
        self._clear_active_buffer(sess, None)
        sess.pending_request = None
        sess.invalidate_announcement()
        if sess.announce_task is not None and not sess.announce_task.done():
            await asyncio.gather(sess.announce_task, return_exceptions=True)
        sess.announce_task = None
        overlay_ok = True
        audio = self._audio_provider() if self._audio_provider else None
        stop_overlay = getattr(audio, "stop_overlay", None)
        if callable(stop_overlay):
            try:
                overlay_ok = bool(await stop_overlay(sid))
            except Exception:
                overlay_ok = False
        if sess.writer_task is not None and not sess.writer_task.done():
            sess.writer_task.cancel()
            await asyncio.gather(sess.writer_task, return_exceptions=True)
        sess.writer_task = None
        output_ok = True
        if sess.output is not None:
            try:
                output_ok = bool(await sess.output.stop())
            except Exception:
                output_ok = False
            if output_ok:
                sess.output = None
        confirmed = overlay_ok and output_ok
        if confirmed:
            sess.active_lease = None
            sess.state = "idle"
            sess.draining_until_end = False
            sess.announcing = False
            sess.metadata = None
            self._clear_artwork(sess)
            await self._push_availability(sid, force=True)
            self._emit(
                "sendspin.state_changed",
                self._public_speaker_state(sid),
                speaker_id=sid,
            )
        return confirmed

    async def discover_servers(self) -> dict:
        """Browse local Sendspin servers without connecting or approving."""
        discover = getattr(self._transport, "discover_servers", None)
        if not callable(discover):
            return {"servers": []}
        try:
            async with asyncio.timeout(5):
                raw = await discover()
        except (OSError, RuntimeError, TimeoutError):
            return {"servers": []}
        if not isinstance(raw, list):
            return {"servers": []}
        servers: list[dict] = []
        seen: set[tuple[str, str]] = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            sid = item.get("server_id")
            raw_url = item.get("url")
            if not isinstance(sid, str) or not sid or not isinstance(raw_url, str):
                continue
            try:
                url = validate_server_url(raw_url)
            except Fault:
                continue
            key = (sid, url)
            if key in seen:
                continue
            seen.add(key)
            entry: dict = {"server_id": sid, "url": url}
            if isinstance(item.get("name"), str) and item["name"]:
                entry["name"] = item["name"][:64]
            if isinstance(item.get("host"), str) and item["host"]:
                entry["host"] = item["host"]
            if type(item.get("port")) is int and 1 <= item["port"] <= 65535:
                entry["port"] = item["port"]
            if isinstance(item.get("path"), str) and item["path"].startswith("/"):
                entry["path"] = item["path"]
            servers.append(entry)
            if len(servers) >= 32:
                break
        return {"servers": servers}

    async def probe_server(self, body: dict) -> dict:
        """Fetch server_id and friendly name for a user-supplied URL."""
        url = validate_server_url(body.get("url"))
        probe = getattr(self._transport, "probe_server", None)
        if not callable(probe):
            raise Fault("unsupported_feature", 409)
        try:
            async with asyncio.timeout(6):
                raw = await probe(url)
        except (OSError, RuntimeError, TimeoutError, ValueError):
            raise Fault("sendspin_probe_failed", 502, retryable=True) from None
        if not isinstance(raw, dict):
            raise Fault("sendspin_probe_failed", 502, retryable=True)
        server_id = raw.get("server_id")
        if (
            not isinstance(server_id, str)
            or not server_id
            or any(ch.isspace() or ord(ch) < 32 for ch in server_id)
        ):
            raise Fault("sendspin_probe_failed", 502, retryable=True)
        name = raw.get("name")
        clean_name = (
            "".join(ch for ch in name if ch.isprintable()).strip()[:64]
            if isinstance(name, str)
            else ""
        )
        return {"server_id": server_id, "url": url, "name": clean_name}

    async def pairing(self, sid: str, body: dict) -> dict:
        """Issue or manage a one-time pairing token for the approved route."""
        request_id = uuid(body.get("request_id", ""))
        action = body.get("action")
        require(action in ("start", "status", "cancel"))
        async with self._config_lock:
            require(
                self._can_connect_speaker(sid)
                and self._config_status == "applied"
                and self._config_revision
                and body.get("config_revision") == self._config_revision
                and body.get("route_id") == self._speakers_cfg[sid].get("route_id"),
                "sendspin_not_ready",
                409,
            )
            assert self._transport is not None and self._server is not None
            require(
                body.get("server_id") == self._server["server_id"]
                and self._transport.connected_server(sid)
                == (self._server["url"], self._server["server_id"]),
                "sendspin_not_ready",
                409,
            )
            if action == "start":
                require(
                    not self._active_lease_for(sid)
                    and self._session(sid).state == "idle",
                    "busy",
                    409,
                )
            epoch = self._session(sid).connection_epoch
            try:
                async with asyncio.timeout(3):
                    result = await self._transport.pairing(sid, str(action), request_id)
            except (OSError, RuntimeError, TimeoutError):
                raise Fault("sendspin_not_ready", 409) from None
            cur = self._sessions.get(sid)
            if (
                cur is not None
                and cur.connection_epoch == epoch
                and isinstance(result, dict)
                and result.get("status") == "paired"
            ):
                self._on_pairing_changed(sid, True)
            return result

    async def reject_request(self, request_id: str, reason: str | None = None) -> dict:
        uuid(request_id)
        for sess in self._sessions.values():
            if (
                sess.pending_request
                and sess.pending_request["request_id"] == request_id
            ):
                code = reason if isinstance(reason, str) and reason else "rejected"
                self._cancel_pending(sess, reason=code)
                await self._push_availability(sess.speaker_id, force=True)
                return {"request_id": request_id, "status": "rejected"}
        raise Fault("not_found", 404)

    async def set_volume(self, lease: dict, args: dict) -> dict:
        """Adjust only this speaker's individual output volume; suppress server echo."""
        sid = lease["speaker_id"]
        sess = self._session(sid)
        async with sess.level_lock:
            if sess.active_lease:
                require(
                    sess.active_lease["lease_id"] == lease["lease_id"]
                    and not sess.draining_until_end,
                    "lease_expired",
                    409,
                )
            if args.get("volume_axis") == "device":
                await self._write_device_level(sess, lease, args)
                return {"volume": sess.volume, "muted": sess.muted}
            if sess.device_epoch:
                proxy = self._proxy_provider()
                route = self._route_for(sid)
                if not proxy or not route or not proxy.mark_mpv_volume:
                    raise Fault("volume_axis_locked", 409)
                require(
                    args["volume"] == sess.volume
                    and proxy.book.valid(lease["lease_id"]),
                    "volume_axis_locked",
                    409,
                )
                proxy.mark_mpv_volume(lease["adapter_id"], route[1])
                proxy.device_volume_leases.discard(lease["lease_id"])
                sess.device_epoch = None
                sess.device_level = None
                sess.pending_level = None
            return await self._set_pcm_volume(sess, args)

    async def _set_pcm_volume(self, sess: _SpeakerSession, args: dict) -> dict:
        sid = sess.speaker_id
        level = max(0.0, min(1.0, float(args["volume"])))
        if sess.output is not None:
            level = sess.output.set_volume(level)
        sess.volume = round(level, 4)
        sess.volume_revision += 1
        vol_int = max(0, min(100, round(sess.reported_volume * 100)))
        sess.last_sent_volume = vol_int
        sess.last_sent_volume_until = self._clock() + ECHO_SUPPRESS_WINDOW_S
        try:
            await self._push_availability(sid, force=True)
        except BaseException:
            sess.last_sent_volume = None
            sess.last_sent_volume_until = 0.0
            raise
        if not sess.connected_to_server or sess.available_reported is None:
            sess.last_sent_volume = None
            sess.last_sent_volume_until = 0.0
        self._emit(
            "sendspin.state_changed",
            self._public_speaker_state(sid),
            speaker_id=sid,
        )
        return {"volume": sess.volume, "muted": sess.muted}

    async def set_mute(self, lease: dict, args: dict) -> dict:
        """Adjust only this speaker's individual output mute; suppress server echo."""
        sid = lease["speaker_id"]
        sess = self._session(sid)
        return await self._set_session_mute(sess, args)

    async def _set_session_mute(self, sess: _SpeakerSession, args: dict) -> dict:
        sid = sess.speaker_id
        muted = bool(args["muted"])
        if sess.output is not None:
            muted = sess.output.set_mute(muted)
        sess.muted = muted
        sess.mute_revision += 1
        if muted:
            sess.invalidate_announcement()
        sess.last_sent_muted = muted
        sess.last_sent_muted_until = self._clock() + ECHO_SUPPRESS_WINDOW_S
        try:
            await self._push_availability(sid, force=True)
        except BaseException:
            sess.last_sent_muted = None
            sess.last_sent_muted_until = 0.0
            raise
        if not sess.connected_to_server or sess.available_reported is None:
            sess.last_sent_muted = None
            sess.last_sent_muted_until = 0.0
        self._emit(
            "sendspin.state_changed",
            self._public_speaker_state(sid),
            speaker_id=sid,
        )
        return {"volume": sess.volume, "muted": sess.muted}

    async def announce(self, lease: dict, args: dict) -> dict:
        """Duck active Sendspin PCM output and mix a local mpv announcement overlay."""
        sid = lease["speaker_id"]
        lid = lease["lease_id"]
        sess = self._session(sid)
        require(self.can_local_announce(), "unsupported_feature", 409)
        require(
            args.get("lease_id") == lid
            and type(args.get("generation")) is int
            and args["generation"] == lease["generation"]
            and type(args.get("stream_generation")) is int
            and args["stream_generation"] == sess.stream_generation
            and type(args.get("announce_epoch")) is int
            and args["announce_epoch"] == sess.announce_epoch
            and not sess.muted
            and not sess.ending,
            "lease_expired",
            409,
        )
        require(not sess.announcing, "busy", 409)
        output = sess.output
        require(
            sess.active_lease is not None
            and sess.active_lease["lease_id"] == lid
            and output is not None
            and output.is_running()
            and not sess.draining_until_end,
            "playback_failed",
            409,
        )
        found = self._route_for(sid)
        require(found is not None, "route_missing", 409)
        assert found is not None
        route, address = found
        adapter = str(route["adapter_id"])
        proxy = self._proxy_provider()
        audio = self._audio_provider() if self._audio_provider else None
        require(proxy is not None and audio is not None, "unsupported_feature", 409)
        assert audio is not None

        url = args["url"]
        ann_vol = float(args.get("announcement_volume", sess.volume))
        duck_ratio = float(args.get("duck_ratio", 0.2))
        fade_ms = int(args.get("fade_ms", 300))

        def valid() -> bool:
            return (
                proxy is not None
                and proxy.book.valid(lid)
                and sess.active_lease is not None
                and sess.active_lease["lease_id"] == lid
                and sess.active_lease["generation"] == args["generation"]
                and sess.stream_generation == args["stream_generation"]
                and sess.announce_epoch == args["announce_epoch"]
                and not sess.muted
                and not sess.ending
                and sess.output is output
                and not sess.draining_until_end
            )

        def set_duck(level: float) -> None:
            setter = getattr(output, "set_duck", None)
            if callable(setter):
                setter(level)

        async def ramp(start: float, end: float) -> None:
            steps = max(1, fade_ms // 25)
            for step in range(1, steps + 1):
                if fade_ms:
                    await asyncio.sleep(fade_ms / steps / 1000.0)
                if not valid():
                    return
                val = end if step == steps else start + (end - start) * step / steps
                set_duck(val)

        sess.announcing = True
        sess.announce_task = asyncio.current_task()
        self._emit(
            "sendspin.state_changed",
            self._public_speaker_state(sid),
            speaker_id=sid,
        )
        result: dict = {}
        try:
            await ramp(1.0, duck_ratio)
            require(valid(), "lease_expired", 409)
            result = await audio.play_overlay(
                sid,
                adapter,
                address,
                {"url": url, "volume": ann_vol, "muted": sess.muted},
                valid,
            )
            if valid():
                await ramp(duck_ratio, 1.0)
        finally:
            set_duck(1.0)
            sess.announcing = False
            if sess.announce_task is asyncio.current_task():
                sess.announce_task = None
            self._emit(
                "sendspin.state_changed",
                self._public_speaker_state(sid),
                speaker_id=sid,
            )
        return {"status": "finished", "result": result}

    async def _send_group_command(
        self, sid: str, sess: _SpeakerSession, cmd: str, body: dict
    ) -> dict:
        if (
            not sess.connected_to_server
            or not sess.controller_active
            or cmd not in sess.supported_commands
            or self._transport is None
        ):
            raise Fault("unsupported_feature", 409)
        if (
            not sess.group_id
            or body.get("group_id") != sess.group_id
            or body.get("connection_epoch") != sess.connection_epoch
        ):
            raise Fault("source_mismatch", 409)
        kwargs: dict[str, object] = {}
        if cmd == "seek":
            pos = body.get("position_ms")
            require(type(pos) is int and pos >= 0)
            kwargs["position_ms"] = pos
        elif cmd == "seek_relative":
            off = body.get("offset_ms")
            require(type(off) is int)
            kwargs["offset_ms"] = off
        await self._transport.send_group_command(sid, cmd, **kwargs)
        return {"status": "sent", "command": cmd}

    async def command(self, sid: str, body: dict) -> dict:
        uuid(sid)
        cmd = body.get("command")
        require(isinstance(cmd, str))
        lease = self._active_lease_for(sid)
        if "idle" in body:
            require(body["idle"] is True and "volume_axis" not in body)
            sess = self._sessions.get(sid)
            if (
                lease
                or not sess
                or not sess.connected_to_server
                or sess.state != "idle"
                or sess.active_lease
                or sess.output
                or not self._compute_ready(sid)[0]
                or body.get("connection_epoch") != sess.connection_epoch
                or body.get("route_id") != self._speakers_cfg[sid]["route_id"]
                or (cmd not in ("volume_set", "mute_set") and cmd not in GROUP_COMMANDS)
            ):
                raise Fault("source_mismatch", 409)
            if cmd in GROUP_COMMANDS:
                return await self._send_group_command(sid, sess, cmd, body)
            # No playback lease or device write is created by an idle level change.
            if cmd == "volume_set":
                require(
                    type(body.get("volume")) in (int, float)
                    and 0 <= body["volume"] <= 1
                )
                return await self._set_pcm_volume(sess, body)
            require(type(body.get("muted")) is bool)
            return await self._set_session_mute(sess, body)
        if not lease or lease.get("source") != "sendspin":
            raise Fault("source_mismatch", 409)
        if cmd == "volume_set":
            require(
                "volume_axis" not in body and not self._session(sid).device_epoch,
                "volume_axis_locked",
                409,
            )
            require(
                type(body.get("volume")) in (int, float) and 0 <= body["volume"] <= 1
            )
            return await self.set_volume(lease, body)
        if cmd == "mute_set":
            require(type(body.get("muted")) is bool)
            return await self.set_mute(lease, body)
        if cmd == "announce":
            url = body.get("url")
            require(isinstance(url, str) and bool(url.strip()))
            if "announcement_volume" in body:
                v = body["announcement_volume"]
                require(type(v) in (int, float) and 0 <= v <= 1)
            if "duck_ratio" in body:
                d = body["duck_ratio"]
                require(type(d) in (int, float) and 0 <= d <= 1)
            if "fade_ms" in body:
                f = body["fade_ms"]
                require(type(f) is int and 0 <= f <= 2000)
            # Keep cancellation of the overlay separate from the HTTP handler.
            task = asyncio.create_task(self.announce(lease, body))
            try:
                return await task
            except TimeoutError:
                raise Fault(
                    "playback_failed",
                    504,
                    recovery="Check the speaker before starting another announcement.",
                ) from None
            except asyncio.CancelledError:
                caller = asyncio.current_task()
                if caller is not None and caller.cancelling():
                    raise
                raise Fault("lease_expired", 409) from None
        if cmd in GROUP_COMMANDS:
            if (
                body.get("lease_id") != lease["lease_id"]
                or type(body.get("generation")) is not int
                or body["generation"] != lease["generation"]
            ):
                raise Fault("source_mismatch", 409)
            return await self._send_group_command(sid, self._session(sid), cmd, body)
        raise Fault("invalid_argument", 422)

    async def _teardown_speaker(self, sid: str, *, release_lease: bool) -> bool:
        if rt := self._reconnect_tasks.pop(sid, None):
            rt.cancel()
            await asyncio.gather(rt, return_exceptions=True)
        if ic := self._inflight_connects.pop(sid, None):
            ic.cancel()
            await asyncio.gather(ic, return_exceptions=True)
        output_ok = True
        sess = self._sessions.get(sid)
        if sess is not None:
            self._cancel_pending(sess)
            if sess.report_task and not sess.report_task.done():
                sess.report_task.cancel()
                await asyncio.gather(sess.report_task, return_exceptions=True)
            sess.invalidate_announcement()
            if sess.announce_task is not None and not sess.announce_task.done():
                await asyncio.gather(sess.announce_task, return_exceptions=True)
            sess.announce_task = None
            audio = self._audio_provider() if self._audio_provider else None
            stop_overlay = getattr(audio, "stop_overlay", None)
            if callable(stop_overlay):
                try:
                    output_ok = bool(await stop_overlay(sid)) and output_ok
                except Exception:
                    output_ok = False
            if release_lease and sess.active_lease is not None:
                proxy = self._proxy_provider()
                if proxy is not None:
                    proxy.release(sess.active_lease)
                output_ok = bool(await self.stop_lease(sess.active_lease)) and output_ok
            elif sess.output is not None:
                try:
                    stopped = bool(await sess.output.stop())
                except Exception:
                    stopped = False
                output_ok = stopped and output_ok
                if stopped:
                    sess.output = None
            sess.available_reported = None
            sess.reported_lead_time_ms = None
            sess.last_sent_volume = None
            sess.last_sent_volume_until = 0.0
            sess.last_sent_muted = None
            sess.last_sent_muted_until = 0.0
            sess.announcing = False
            sess.metadata = None
            self._clear_artwork(sess)
        transport_ok = True
        if self._transport is not None:
            await self._transport.disconnect(sid)
            transport_ok = not self._transport.is_connected(sid)
        if sess is not None and transport_ok:
            sess.connected_to_server = False
            sess.paired = None
            sess.connected_server_url = None
            sess.connected_server_id = None
            sess.connected_route_id = None
        return output_ok and transport_ok

    def _has_live_resources(self, sid: str) -> bool:
        sess = self._sessions.get(sid)
        if sess is not None and (
            sess.connected_to_server
            or sess.output is not None
            or sess.active_lease is not None
        ):
            return True
        return bool(self._transport is not None and self._transport.is_connected(sid))

    async def _finish_pending_teardown(self, sid: str) -> None:
        """Called under the config lock. Never commit a pending config here."""
        if sid not in self._pending_teardown:
            return
        try:
            confirmed = await self._teardown_speaker(sid, release_lease=True)
        except Exception:
            return
        if confirmed and not self._has_live_resources(sid):
            # The requested config independently blocks a disabled/changed route.
            self._pending_teardown.discard(sid)
            self._save_config()

    async def _retry_teardown_speaker(self, sid: str, epoch: int) -> None:
        try:
            async with self._config_lock:
                if epoch == self._connect_epoch:
                    await self._finish_pending_teardown(sid)
        finally:
            if self._teardown_tasks.get(sid) is asyncio.current_task():
                self._teardown_tasks.pop(sid, None)

    async def on_speaker_removed(self, sid: str, route_id: str) -> None:
        async with self._config_lock:
            await self._remove_speaker_locked(sid, route_id)

    async def _remove_speaker_locked(self, sid: str, route_id: str) -> None:
        cfg = self._speakers_cfg.get(sid)
        if cfg and cfg.get("route_id") not in (None, route_id):
            return
        self._connect_epoch += 1
        if cfg is not None:
            self._speakers_cfg.pop(sid, None)
            self._save_config()
        sess = self._sessions.get(sid)
        client_id = sess.client_id if sess else None
        if client_id is None:
            row = self._db.db.execute(
                "SELECT client_id FROM sendspin_clients WHERE speaker_id=?", (sid,)
            ).fetchone()
            client_id = str(row[0]) if row else None
        await self._teardown_speaker(sid, release_lease=True)
        if client_id is not None:
            remover = getattr(self._transport, "remove_client", None)
            if callable(remover):
                await remover(sid, client_id)
            self._db.delete_sendspin_client(sid)
        self._sessions.pop(sid, None)
        self._emit("sendspin.state_changed", self.state())

    def tick(self) -> None:
        now = self._clock()
        for sid in list(self._pending_teardown):
            if (
                not self._config_lock.locked()
                and sid not in self._teardown_tasks
                and (self._has_live_resources(sid) or self._config_status == "applied")
            ):
                self._teardown_tasks[sid] = asyncio.create_task(
                    self._retry_teardown_speaker(sid, self._connect_epoch)
                )
        for sid, sess in list(self._sessions.items()):
            pending = sess.pending_request
            if pending is not None and now >= pending["deadline"]:
                self._cancel_pending(sess, reason="sendspin_request_expired")
                self._emit(
                    "sendspin.error",
                    {"speaker_id": sid, "error_code": "sendspin_request_expired"},
                    speaker_id=sid,
                )
            elif (
                not sess.connected_to_server
                and self._can_connect_speaker(sid)
                and now >= sess.reconnect_at
                and sid not in self._reconnect_tasks
                and sid not in self._inflight_connects
            ):
                self._reconnect_tasks[sid] = asyncio.create_task(
                    self._reconnect_speaker(sid)
                )
            elif sess.connected_to_server:
                if (
                    sess.device_epoch
                    and sess.active_lease
                    and not sess.level_lock.locked()
                ):
                    route = self._route_for(sid)
                    if route:
                        self._read_device_level(sess, sess.active_lease, route[1])
                self._sync_lead_time(sid)
                if not sess.availability_lock.locked() and (
                    sess.report_rejection
                    or sess.available_reported != self._compute_available(sid)
                ):
                    asyncio.create_task(self._push_availability(sid))

    async def on_session_change(self, *, authorized: bool) -> None:
        if not authorized:
            await self.revoke()
            return
        if not self._has_session():
            return
        async with self._config_lock:
            if not self._has_session():
                return
            self._revoked = False
            for sid in sorted(self._pending_teardown):
                await self._finish_pending_teardown(sid)
            await self._sync_connections()

    async def revoke(self) -> None:
        self._revoked = True
        self._connect_epoch += 1
        tasks = [
            *self._reconnect_tasks.values(),
            *self._inflight_connects.values(),
            *self._teardown_tasks.values(),
        ]
        self._reconnect_tasks.clear()
        self._inflight_connects.clear()
        self._teardown_tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        async with self._config_lock:
            await self._revoke_locked()

    async def _revoke_locked(self) -> None:
        pending_added = False
        for sid in sorted(
            set(self._sessions) | set(self._speakers_cfg) | set(self._pending_teardown)
        ):
            try:
                ok = await self._teardown_speaker(sid, release_lease=True)
            except Exception:
                ok = False
            if not ok and sid not in self._pending_teardown:
                self._pending_teardown.add(sid)
                pending_added = True
        if pending_added:
            self._save_config()
        for ws in tuple(self._clients):
            with suppress(Exception):
                await ws.close(code=1008)
        self._clients.clear()
        self._queues.clear()

    async def stop(self) -> None:
        await self.revoke()
        for task in list(self._stream_tasks.values()):
            task.cancel()
        await asyncio.gather(*self._stream_tasks.values(), return_exceptions=True)
        self._stream_tasks.clear()
