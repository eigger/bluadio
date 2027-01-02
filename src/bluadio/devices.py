"""Common Bluetooth device registration, shared ownership, reconnect, and WSS events.

All ownership transitions occur synchronously on the service event loop before
awaiting the Bluetooth backend. Never expose raw Bluetooth addresses in HTTP
responses, WebSocket events, errors, or logs.
"""

import asyncio
import json
import sqlite3
import time
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from uuid import uuid4

from aiohttp import web

from .audio_capture import DEFAULT_MAX_DURATION_S
from .audio_input import AudioInputManager
from .avrcp import MEDIA_INPUT_SOURCES, AvrcpManager, quantize_volume
from .battery import BatteryMonitor
from .bluez import AUDIO_INPUT_UUIDS, AVRCP_UUIDS, BATTERY_SERVICE, HID_UUIDS, SINK
from .device_info import sanitize_device_info
from .hid import (
    DEFAULT_LEARN_TIMEOUT_S,
    MAX_LEARN_TIMEOUT_S,
    MIN_LEARN_TIMEOUT_S,
    HidManager,
)
from .hid_evdev import GAMEPAD_ABS_NAMES, KEY_CONTROL_NAMES
from .ledger import Fault, integer, key, require, signature, uuid
from .profile_switch import (
    A2DP_PROFILE,
    HFP_PROFILE,
    ProfileTransitionManager,
    is_a2dp_profile,
)
from .runtime import (
    AudioCaptureBackend,
    Database,
    DeviceBackend,
    HidBackend,
    ProfileBackend,
)

SUPPORTED_FEATURES = ("audio_output", "battery", "avrcp", "hid_input", "audio_input")
PAIRING_MODES = ("just_works", "display_pin")
RECONNECT_POLICIES = ("off", "auto")
RECONNECT_BACKOFF_S = (5.0, 10.0, 20.0, 40.0, 60.0)
FLAP_WINDOW_S = 60.0
FLAP_LIMIT = 3
DEVICE_WS_QUEUE_SIZE = 256
HID_RESCAN_INTERVAL_S = 2.0
STORAGE_RECOVERY = "Check disk space and database permissions, then retry."


def _alias(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 256:
        raise Fault("invalid_argument", 422)
    return value.strip() or None


def _features_list(value: object, *, default: list[str] | None = None) -> list[str]:
    if value is None:
        return list(default) if default is not None else []
    require(isinstance(value, list))
    assert isinstance(value, list)
    result: list[str] = []
    for item in value:
        require(isinstance(item, str))
        if item not in SUPPORTED_FEATURES:
            raise Fault(
                "unsupported_feature",
                409,
                recovery=f"Supported features in this build: {', '.join(SUPPORTED_FEATURES)}.",
            )
        if item not in result:
            result.append(item)
    return result


def _allowlist(value: object, *, default: list[str] | None = None) -> list[str]:
    if value is None:
        return list(default) if default is not None else []
    require(
        isinstance(value, list)
        and len(value) <= len(KEY_CONTROL_NAMES) + len(GAMEPAD_ABS_NAMES) + 2
    )
    assert isinstance(value, list)
    result: list[str] = []
    for item in value:
        require(isinstance(item, str) and 0 < len(item) <= 64)
        if item not in result:
            result.append(item)
    return result


def _gesture_controls(
    value: object,
    input_allowlist: list[str],
    *,
    default: list[str] | None = None,
) -> list[str]:
    if value is None:
        return list(default) if default is not None else []
    require(isinstance(value, list) and len(value) <= len(KEY_CONTROL_NAMES))
    assert isinstance(value, list)
    allow = set(input_allowlist)
    result: list[str] = []
    for item in value:
        require(isinstance(item, str) and item in KEY_CONTROL_NAMES)
        require(item in allow)
        if item not in result:
            result.append(item)
    return result


def _capabilities_from_info(
    uuids: list[str],
    *,
    battery_available: bool = False,
    avrcp_volume_available: bool = False,
    hid_available: bool = False,
    audio_input_available: bool = False,
) -> list[str]:
    caps: list[str] = []
    lower = {str(u).lower() for u in uuids}
    if SINK in lower:
        caps.append("audio_output")
    if battery_available or BATTERY_SERVICE in lower:
        caps.append("battery")
    if avrcp_volume_available or any(u in lower for u in AVRCP_UUIDS):
        caps.append("avrcp")
    if hid_available or any(u in lower for u in HID_UUIDS):
        caps.append("hid_input")
    if audio_input_available or any(u in lower for u in AUDIO_INPUT_UUIDS):
        caps.append("audio_input")
    return sorted(caps)


def _storage_fault(exc: BaseException) -> Fault:
    return Fault(
        "storage_error",
        503,
        retryable=True,
        recovery=STORAGE_RECOVERY,
    )


@dataclass
class _DeviceRecord:
    device_id: str
    device_key: str
    adapter_id: str
    address: str
    speaker_id: str | None
    owned: bool
    config_revision: int
    device_name: str
    display_name: str | None
    enabled_features: list[str]
    reconnect_policy: str
    input_allowlist: list[str]
    media_input_source: str = "avrcp"
    gesture_controls: list[str] = field(default_factory=list)
    pointer_interval_ms: int = 250
    same_headset_switching: bool = False
    paired: bool | None = True
    connected: bool = False
    connection_epoch: str | None = None
    capabilities: list[str] = field(default_factory=list)
    uuids: list[str] = field(default_factory=list)
    device_info: dict[str, str] = field(default_factory=dict)
    explicit_hold: bool = False
    uncertain_disconnect: bool = False
    user_disconnected: bool = False
    reconnect_state: str = "idle"
    reconnect_failures: int = 0
    last_error: dict | None = None
    avrcp_failed: bool = False
    next_attempt_at: float = 0.0
    disconnect_times: list[float] = field(default_factory=list)
    state_seq: int = 0


@dataclass
class _DeviceClient:
    stream_id: str
    queue: deque[dict] = field(default_factory=deque)
    wakeup: asyncio.Event = field(default_factory=asyncio.Event)
    sequence: int = 0
    sender: asyncio.Task | None = None


class DeviceManager:
    """Manages common Bluetooth device registrations, passive battery, and events."""

    def __init__(
        self,
        bridge_id: str,
        store: Database,
        backend: DeviceBackend,
        clock: Callable[[], float],
        *,
        has_session: Callable[[], bool] | None = None,
        is_maintenance: Callable[[], bool] | None = None,
        is_adapter_busy: Callable[[str], bool] | None = None,
        is_adapter_available: Callable[[str], bool] | None = None,
        adapter_role: Callable[[str], str] | None = None,
        external_link_users: Callable[[str, str], set[str] | None] | None = None,
        external_bond_users: Callable[[str, str], set[str] | None] | None = None,
        find_route_by_key: Callable[[str], dict | None] | None = None,
        find_route_by_sid: Callable[[str], dict | None] | None = None,
        find_candidate: Callable[[dict], tuple[str, dict]] | None = None,
        yield_scan: Callable[[str], Awaitable[None]] | None = None,
        has_external_request: Callable[[str], bool] | None = None,
        hid: HidBackend | None = None,
        adapter_address: Callable[[str], str | None] | None = None,
        audio_input_backend: AudioCaptureBackend | None = None,
        is_speaker_playing: Callable[[str], bool] | None = None,
        profile_backend: ProfileBackend | None = None,
        epoch: str | None = None,
    ) -> None:
        self.bridge_id = bridge_id
        self.store = store
        self.db = store.db
        self.backend = backend
        self.hid_backend = hid
        self.audio_input_backend = audio_input_backend
        self.profile_backend = profile_backend
        self.is_speaker_playing = is_speaker_playing or (lambda _sid: False)
        self.adapter_address = adapter_address
        self.clock = clock
        self.has_session = has_session or (lambda: True)
        self.is_maintenance = is_maintenance or (lambda: False)
        self.is_adapter_busy = is_adapter_busy or (lambda _a: False)
        self.is_adapter_available = is_adapter_available or (lambda _a: True)
        self.adapter_role = adapter_role or (lambda _a: "dual")
        self.external_link_users = external_link_users or (lambda _a, _addr: set())
        self.external_bond_users = external_bond_users or (lambda _a, _addr: set())
        self.find_route_by_key = find_route_by_key or (lambda _k: None)
        self.find_route_by_sid = find_route_by_sid or (lambda _sid: None)
        self.find_candidate = find_candidate
        self.yield_scan = yield_scan
        self.has_external_request = has_external_request
        self.epoch = epoch or str(uuid4())

        self.battery = BatteryMonitor()
        self.avrcp = AvrcpManager()
        self.hid = HidManager(clock, self._emit_hid_input, self._emit_hid_learned)
        self.profiles = ProfileTransitionManager()
        self.audio_input = AudioInputManager(
            clock,
            self._emit,
            backend=audio_input_backend,
            on_stream_started=self._on_audio_input_started,
            on_session_finalized=self._on_audio_input_finalized,
        )
        self._restore_tasks: dict[str, asyncio.Task] = {}
        self._avrcp_registered: set[str] = set()
        self._avrcp_dirty: set[str] = set()
        self._avrcp_lock = asyncio.Lock()
        self._avrcp_tasks: set[asyncio.Task] = set()
        self._records: dict[str, _DeviceRecord] = {}
        self.finite_capture_valid: Callable[[dict, dict], bool] | None = None
        self.finite_capture_admit: Callable[[dict, dict], bool] | None = None
        self.finite_capture_created: Callable[[dict, str], None] | None = None
        self.finite_capture_finalized: Callable[[dict, str, str], None] | None = None
        self._finite_capture_proofs: dict[str, dict] = {}
        self._by_key: dict[str, str] = {}
        self._reg_tasks: dict[str, asyncio.Task] = {}
        self._reg_targets: dict[str, tuple[str, str, str]] = {}
        self._ephemeral_pins: dict[str, dict] = {}
        self._cancelled_jobs: set[str] = set()
        self._last_hid_rescan: float = 0.0
        self._op_tasks: dict[str, asyncio.Task] = {}
        self._reconnect_tasks: dict[str, asyncio.Task] = {}
        self._inflight: dict[str, asyncio.Future] = {}
        self._quarantined_adapters: set[str] = set()
        self._clients: dict[web.WebSocketResponse, _DeviceClient] = {}

        with self.db:
            # Only committed successes can have exposed a stream token.
            self.db.execute(
                "UPDATE device_requests SET result=json_set(result,'$.status','cancelled',"
                "'$.error_code','cancelled') WHERE json_extract(result,'$.status')='pending' "
                "AND json_extract(result,'$.kind')='audio_input_session'"
            )
            self.db.execute(
                "UPDATE device_requests SET result=json_set(result,'$.status','unknown') "
                "WHERE json_extract(result,'$.status')='pending'"
            )
        self._load()
        # Subscribe before any snapshot read so early live signals are never lost.
        self.backend.set_device_observer(self._on_backend_event)
        if self.hid_backend is not None:
            self.hid_backend.set_observer(self._on_hid_event)
            self._sync_hid_backend()

    def _load(self) -> None:
        rows = self.db.execute(
            "SELECT device_id, device_key, adapter_id, address, speaker_id, "
            "owned, config_revision, body FROM devices"
        ).fetchall()
        for did, dkey, aid, addr, sid, owned, rev, raw in rows:
            body = json.loads(raw)
            rec = _DeviceRecord(
                device_id=did,
                device_key=dkey,
                adapter_id=aid,
                address=addr.upper(),
                speaker_id=sid,
                owned=bool(owned),
                config_revision=int(rev),
                device_name=body.get("device_name", "Bluetooth"),
                display_name=body.get("display_name"),
                enabled_features=list(body.get("enabled_features", ["battery"])),
                reconnect_policy=body.get("reconnect_policy", "off"),
                input_allowlist=list(body.get("input_allowlist", [])),
                media_input_source=body.get("media_input_source", "avrcp"),
                gesture_controls=list(body.get("gesture_controls", [])),
                pointer_interval_ms=body.get("pointer_interval_ms", 250),
                same_headset_switching=bool(body.get("same_headset_switching", False)),
                capabilities=list(body.get("capabilities", [])),
                uuids=list(body.get("uuids", [])),
                device_info=sanitize_device_info(body.get("device_info")),
                paired=body.get("paired", True),
            )
            self.profiles.load(did, body)
            self._records[did] = rec
            self._by_key[dkey] = did

    def _save_record(self, rec: _DeviceRecord) -> None:
        body = {
            "device_name": rec.device_name,
            "display_name": rec.display_name,
            "enabled_features": rec.enabled_features,
            "reconnect_policy": rec.reconnect_policy,
            "input_allowlist": rec.input_allowlist,
            "media_input_source": rec.media_input_source,
            "gesture_controls": rec.gesture_controls,
            "pointer_interval_ms": rec.pointer_interval_ms,
            "same_headset_switching": rec.same_headset_switching,
            "capabilities": rec.capabilities,
            "uuids": rec.uuids,
            "device_info": rec.device_info,
            "paired": rec.paired,
            **self.profiles.serialize(rec.device_id),
        }
        self.db.execute(
            "INSERT INTO devices VALUES(?,?,?,?,?,?,?,?) "
            "ON CONFLICT(device_id) DO UPDATE SET "
            "adapter_id=excluded.adapter_id, address=excluded.address, "
            "speaker_id=excluded.speaker_id, owned=excluded.owned, "
            "config_revision=excluded.config_revision, body=excluded.body",
            (
                rec.device_id,
                rec.device_key,
                rec.adapter_id,
                rec.address,
                rec.speaker_id,
                int(rec.owned),
                rec.config_revision,
                json.dumps(body),
            ),
        )

    def _find_by_addr(self, adapter_id: str, address: str) -> _DeviceRecord | None:
        target = address.upper()
        for rec in self._records.values():
            if rec.adapter_id == adapter_id and rec.address == target:
                return rec
        return None

    # Shared ownership & adapter exclusivity queries

    def _adapter_busy_for_ops(self, adapter_id: str) -> bool:
        return (
            self.is_adapter_busy(adapter_id)
            or adapter_id in self.audio_input.active_adapter_ids()
            or any(
                rec.adapter_id == adapter_id
                and self.profiles.is_transitioning(rec.device_id)
                for rec in self._records.values()
            )
        )

    def busy_adapters(self) -> set[str]:
        """Adapters currently executing device pairing/ops/reconnect or quarantined.

        Passive or idle connected non-audio devices never occupy audio adapters.
        """
        busy = set(self._quarantined_adapters)
        busy.update(self.audio_input.active_adapter_ids())
        for rec in self._records.values():
            if self.profiles.is_transitioning(rec.device_id):
                busy.add(rec.adapter_id)
        for aid, _addr, _dkey in self._reg_targets.values():
            busy.add(aid)
        for did in (*self._op_tasks.keys(), *self._reconnect_tasks.keys()):
            if op_rec := self._records.get(did):
                busy.add(op_rec.adapter_id)
        return busy

    def is_link_held(self, adapter_id: str, address: str) -> bool:
        """True only when a device actively holds the link or has an uncertain op.

        Passive battery observation alone does NOT hold the link, preserving
        normal idle audio speaker disconnect behavior.
        """
        target = address.upper()
        for aid, addr, _dkey in self._reg_targets.values():
            if aid == adapter_id and addr == target:
                return True
        rec = self._find_by_addr(adapter_id, target)
        if rec is None:
            return False
        return (
            rec.explicit_hold
            or rec.uncertain_disconnect
            or (rec.connected and "hid_input" in rec.enabled_features)
            or rec.device_id in self.audio_input.active_device_ids()
            or self.profiles.is_transitioning(rec.device_id)
            or rec.device_id in self._op_tasks
            or rec.device_id in self._reconnect_tasks
        )

    def is_bond_shared(self, adapter_id: str, address: str) -> bool:
        """True when any registered device or in-flight registration uses this bond."""
        target = address.upper()
        for aid, addr, _dkey in self._reg_targets.values():
            if aid == adapter_id and addr == target:
                return True
        return self._find_by_addr(adapter_id, target) is not None

    # Request tracking

    def request(self, rid: str, fingerprint: str | None = None) -> dict | None:
        valid_rid = uuid(rid)
        row = self.db.execute(
            "SELECT fingerprint, result FROM device_requests WHERE id=?", (valid_rid,)
        ).fetchone()
        if not row:
            if (
                fingerprint
                and self.has_external_request
                and self.has_external_request(valid_rid)
            ):
                raise Fault("request_conflict", 409)
            return None
        require(not fingerprint or row[0] == fingerprint, "request_conflict", 409)
        return json.loads(row[1])

    def _record_request(self, rid: str, fp: str, kind: str, **extra: object) -> None:
        result: dict = {"kind": kind, "status": "pending", "error_code": None}
        result.update(extra)
        self.db.execute(
            "INSERT INTO device_requests VALUES(?,?,?,?)",
            (rid, fp, json.dumps(result), result.get("job_id")),
        )

    def _finish_request(
        self, rid: str, status: str, error_code: str | None = None, **extra: object
    ) -> dict:
        row = self.db.execute(
            "SELECT result FROM device_requests WHERE id=?", (rid,)
        ).fetchone()
        assert row is not None
        result = json.loads(row[0])
        result.update(status=status, error_code=error_code, **extra)
        self.db.execute(
            "UPDATE device_requests SET result=? WHERE id=?",
            (json.dumps(result), rid),
        )
        return result

    async def _resolve_existing(
        self,
        rid: str,
        existing: dict,
        result_builder: Callable[[dict], dict],
    ) -> dict:
        status = existing.get("status")
        if status == "succeeded":
            return result_builder(existing)
        if status == "pending":
            fut = self._inflight.get(rid)
            if fut is not None:
                return await asyncio.shield(fut)
            raise Fault(
                "outcome_unknown",
                409,
                recovery="Query GET /v1/devices to verify state before retrying.",
            )
        if status == "unknown":
            raise Fault(
                "outcome_unknown",
                409,
                recovery="Query GET /v1/devices to verify state before retrying with a new request_id.",
            )
        raise Fault(existing.get("error_code") or str(status or "failed"), 409)

    def job(self, jid: str) -> dict | None:
        row = self.db.execute(
            "SELECT result FROM device_requests WHERE job=?", (uuid(jid),)
        ).fetchone()
        if not row:
            return None
        result = json.loads(row[0])
        if (
            result.get("status") == "pending"
            and jid not in self._cancelled_jobs
            and jid in self._ephemeral_pins
        ):
            result["pin"] = dict(self._ephemeral_pins[jid])
        return result

    async def cancel_job(self, jid: str) -> dict | None:
        result = self.job(jid)
        if result is None:
            return None
        # Immediately revoke ephemeral PIN before awaiting cancellation.
        self._cancelled_jobs.add(jid)
        self._ephemeral_pins.pop(jid, None)
        task = self._reg_tasks.get(jid)
        if task and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await asyncio.wait([task], timeout=5)
        return self.job(jid)

    # Public payloads (never expose raw Bluetooth addresses)

    def _hid_status(self, rec: _DeviceRecord) -> dict:
        if "hid_input" not in rec.enabled_features:
            return {
                "state": "disabled",
                "subtype": None,
                "permission_state": "ok",
                "recovery": None,
                "learning": self.hid.has_active_learn(rec.device_id),
            }
        if self.hid_backend is not None:
            raw = self.hid_backend.status(rec.device_id)
        else:
            raw = {
                "state": "unavailable",
                "subtype": None,
                "permission_state": "ok",
                "recovery": None,
            }
        return {
            "state": raw.get("state", "unavailable"),
            "subtype": raw.get("subtype"),
            "permission_state": raw.get("permission_state", "ok"),
            "recovery": raw.get("recovery"),
            "learning": self.hid.has_active_learn(rec.device_id),
        }

    def _public(self, rec: _DeviceRecord) -> dict:
        battery = self.battery.get(rec.device_id)
        attr_status, attr_reason = self.avrcp.get_attribution(rec.device_id)
        avrcp_vol = self._volume_status(rec)
        hid_state = self._hid_status(rec)
        ai_state = self.audio_input.device_status(rec.device_id)
        ts = self.profiles.get(rec.device_id)
        profiles = {
            "audio_output": (
                "connected"
                if rec.connected and "audio_output" in rec.capabilities
                else "disconnected"
                if "audio_output" in rec.capabilities
                else "unsupported"
            ),
            "battery": (
                "available"
                if battery["available"]
                else "unavailable"
                if "battery" in rec.capabilities
                else "unsupported"
            ),
            "avrcp": (
                "connected"
                if rec.connected and "avrcp" in rec.capabilities
                else "disconnected"
                if "avrcp" in rec.capabilities
                else "unsupported"
            ),
            "hid_input": (
                "permission_denied"
                if hid_state["permission_state"] == "permission_denied"
                else "connected"
                if rec.connected
                and hid_state["state"] == "connected"
                and "hid_input" in rec.enabled_features
                else "disconnected"
                if "hid_input" in rec.capabilities
                else "unsupported"
            ),
            "audio_input": (
                "capturing"
                if ai_state["state"] == "capturing"
                else "connected"
                if rec.connected and "audio_input" in rec.capabilities
                else "disconnected"
                if "audio_input" in rec.capabilities
                else "unsupported"
            ),
        }
        result = {
            "device_id": rec.device_id,
            "device_key": rec.device_key,
            "adapter_id": rec.adapter_id,
            "speaker_id": rec.speaker_id,
            "name": rec.display_name or rec.device_name,
            "device_name": rec.device_name,
            "display_name": rec.display_name,
            "address_suffix": rec.address[-5:],
            "paired": rec.paired,
            "connected": rec.connected,
            "connection_epoch": rec.connection_epoch,
            "profiles": profiles,
            "capabilities": list(rec.capabilities),
            "enabled_features": list(rec.enabled_features),
            "config_revision": rec.config_revision,
            "reconnect_policy": rec.reconnect_policy,
            "reconnect_state": rec.reconnect_state,
            **({"last_error": dict(rec.last_error)} if rec.last_error else {}),
            "input_allowlist": list(rec.input_allowlist),
            "standard_hid_keys": True,
            "gesture_controls": list(rec.gesture_controls),
            "pointer_interval_ms": rec.pointer_interval_ms,
            "media_input_source": rec.media_input_source,
            "input_attribution": attr_status,
            "input_attribution_reason": attr_reason,
            "avrcp_volume": avrcp_vol,
            "hid": hid_state,
            "audio_input": ai_state,
            "battery": battery,
            "profile_transition": ts.state,
            "output_ready": ts.output_ready,
            "same_headset_switching": rec.same_headset_switching,
        }
        if rec.device_info:
            result["device_info"] = dict(rec.device_info)
        return result

    def list_devices(self) -> dict:
        return {"devices": [self._public(rec) for rec in self._records.values()]}

    def get_device(self, device_id: str) -> dict:
        rec = self._records.get(uuid(device_id))
        if rec is None:
            raise Fault("not_found", 404)
        return self._public(rec)

    # Registration

    def register(self, body: dict) -> dict:
        rid = uuid(body["request_id"])
        dkey = key(body["device_key"])
        adapter_id = body["adapter_id"]
        require(isinstance(adapter_id, str) and bool(adapter_id))
        enabled_features = _features_list(
            body.get("enabled_features"), default=["battery"]
        )
        reconnect_policy = body.get("reconnect_policy", "off")
        require(reconnect_policy in RECONNECT_POLICIES)
        display_name = _alias(body.get("display_name"))
        input_allowlist = _allowlist(body.get("input_allowlist"), default=[])
        gesture_controls = _gesture_controls(
            body.get("gesture_controls"), input_allowlist, default=[]
        )
        media_input_source = body.get("media_input_source", "avrcp")
        require(media_input_source in MEDIA_INPUT_SOURCES)
        pairing_mode = body.get("pairing_mode", "just_works")
        require(pairing_mode in PAIRING_MODES)
        same_headset_switching = body.get("same_headset_switching", False)
        require(type(same_headset_switching) is bool)
        req_sid = body.get("speaker_id")
        if req_sid is not None:
            req_sid = uuid(req_sid)

        fp = signature({"register": body})
        existing = self.request(rid, fp)
        if existing is not None:
            return {"job_id": existing["job_id"], "request_id": rid}

        require(not self.is_maintenance(), "busy", 409)
        require(
            self.is_adapter_available(adapter_id)
            and self.adapter_role(adapter_id) != "disabled",
            "adapter_unavailable",
            409,
        )
        if adapter_id in self._quarantined_adapters:
            raise Fault(
                "outcome_unknown",
                409,
                recovery="Adapter pairing state is uncertain. Wait for BlueZ restart or reboot before retrying.",
            )
        require(not self._adapter_busy_for_ops(adapter_id), "busy", 409)
        if any(a == adapter_id for a, _addr, _dk in self._reg_targets.values()):
            raise Fault("busy", 409)
        if dkey in self._by_key:
            raise Fault(
                "already_registered",
                409,
                recovery="Update or remove the existing device before registering again.",
            )
        if any(dk == dkey for _a, _addr, dk in self._reg_targets.values()):
            raise Fault("busy", 409)

        has_cand = "scan_id" in body or "candidate_id" in body
        linked_sid: str | None = None
        if has_cand:
            require("scan_id" in body and "candidate_id" in body)
            require(self.find_candidate is not None, "adapter_unavailable", 409)
            assert self.find_candidate is not None
            address, cand = self.find_candidate(body)
            address = address.upper()
            name = str(cand.get("name") or "Bluetooth")
            route = self.find_route_by_key(dkey)
            if route is not None:
                if route["adapter_id"] != adapter_id:
                    raise Fault("identity_conflict", 409)
                if req_sid is not None and req_sid != route["speaker_id"]:
                    raise Fault("identity_conflict", 409)
                linked_sid = route["speaker_id"]
            elif req_sid is not None:
                other = self.find_route_by_sid(req_sid)
                if other is not None:
                    raise Fault("identity_conflict", 409)
                linked_sid = req_sid
        elif req_sid is not None:
            route = self.find_route_by_sid(req_sid)
            if route is None:
                raise Fault("not_found", 404)
            if route["device_key"] != dkey or route["adapter_id"] != adapter_id:
                raise Fault("identity_conflict", 409)
            address = str(route["address"]).upper()
            name = str(route.get("device_name") or "Bluetooth")
            linked_sid = req_sid
        else:
            raise Fault("invalid_argument", 422)

        jid = str(uuid4())
        try:
            with self.db:
                self._record_request(
                    rid,
                    fp,
                    "device_registration",
                    job_id=jid,
                    device_key=dkey,
                    adapter_id=adapter_id,
                )
        except (sqlite3.Error, OSError) as exc:
            raise _storage_fault(exc) from exc
        self._reg_targets[jid] = (adapter_id, address, dkey)
        task = asyncio.create_task(
            self._register_task(
                jid=jid,
                rid=rid,
                dkey=dkey,
                adapter_id=adapter_id,
                address=address,
                fallback_name=name,
                speaker_id=linked_sid,
                display_name=display_name,
                enabled_features=enabled_features,
                reconnect_policy=reconnect_policy,
                input_allowlist=input_allowlist,
                gesture_controls=gesture_controls,
                media_input_source=media_input_source,
                pairing_mode=pairing_mode,
                same_headset_switching=same_headset_switching,
            )
        )
        self._reg_tasks[jid] = task
        return {"job_id": jid, "request_id": rid}

    async def _register_task(
        self,
        *,
        jid: str,
        rid: str,
        dkey: str,
        adapter_id: str,
        address: str,
        fallback_name: str,
        speaker_id: str | None,
        display_name: str | None,
        enabled_features: list[str],
        reconnect_policy: str,
        input_allowlist: list[str],
        gesture_controls: list[str] | None = None,
        media_input_source: str = "avrcp",
        pairing_mode: str = "just_works",
        same_headset_switching: bool = False,
    ) -> None:
        made = False
        saved = False
        uncertain_pair = False

        def valid() -> bool:
            return (
                jid not in self._cancelled_jobs
                and self.has_session()
                and not self.is_maintenance()
                and self.is_adapter_available(adapter_id)
                and self.adapter_role(adapter_id) != "disabled"
                and not self._adapter_busy_for_ops(adapter_id)
                and adapter_id not in self._quarantined_adapters
            )

        def on_pin(code: str, entered: int | None) -> None:
            if valid():
                # In-memory only while pairing job is pending; never persisted or logged.
                self._ephemeral_pins[jid] = {"code": code, "entered": entered}

        try:
            async with asyncio.timeout(55):
                if self.yield_scan is not None:
                    await self.yield_scan(adapter_id)
                require(valid(), "cancelled", 409)
                try:
                    made = await self.backend.pair_device(
                        adapter_id,
                        address,
                        valid,
                        can_remove=lambda: (
                            self.external_bond_users(adapter_id, address) == set()
                            and self.external_link_users(adapter_id, address) == set()
                        ),
                        on_pin=on_pin if pairing_mode == "display_pin" else None,
                    )
                except TimeoutError:
                    uncertain_pair = True
                    self._quarantined_adapters.add(adapter_id)
                    raise
                self._ephemeral_pins.pop(jid, None)
                require(valid(), "cancelled", 409)
                info = await self.backend.inspect_device(adapter_id, address)
                require(valid(), "cancelled", 409)
                if dkey in self._by_key:
                    raise Fault("already_registered", 409)
                uuids = list(info["uuids"]) if info else []
                bat_avail = bool(info and info.get("battery_available"))
                vol_snap = self.backend.avrcp_volume_snapshot(adapter_id, address)
                vol_avail = bool(vol_snap and vol_snap.get("available"))
                name = (info.get("name") if info else "") or fallback_name
                caps = _capabilities_from_info(
                    uuids,
                    battery_available=bat_avail,
                    avrcp_volume_available=vol_avail,
                )
                did = str(uuid4())
                connected = bool(info and info.get("connected"))
                conn_epoch = str(uuid4()) if connected else None
                rec = _DeviceRecord(
                    device_id=did,
                    device_key=dkey,
                    adapter_id=adapter_id,
                    address=address,
                    speaker_id=speaker_id,
                    owned=made,
                    config_revision=1,
                    device_name=name,
                    display_name=display_name,
                    enabled_features=enabled_features,
                    reconnect_policy=reconnect_policy,
                    input_allowlist=input_allowlist,
                    gesture_controls=list(gesture_controls or []),
                    media_input_source=media_input_source,
                    same_headset_switching=same_headset_switching,
                    paired=True,
                    connected=connected,
                    connection_epoch=conn_epoch,
                    capabilities=caps,
                    uuids=uuids,
                    device_info=sanitize_device_info((info or {}).get("device_info")),
                )
                with self.db:
                    self._save_record(rec)
                    self._finish_request(
                        rid, "succeeded", device_id=did, speaker_id=speaker_id
                    )
                saved = True
                self._records[did] = rec
                self._by_key[dkey] = did
                if connected and conn_epoch is not None:
                    self.battery.on_connected(did, conn_epoch)
                    self.avrcp.on_connected(did, conn_epoch)
                    self.hid.on_connected(did, conn_epoch)
                    bat_update = None
                    if info is not None:
                        bat_update = self.battery.observe(
                            did,
                            connection_epoch=conn_epoch,
                            percentage=info.get("battery_percentage"),
                            source=info.get("battery_source"),
                            available=bool(info.get("battery_available")),
                            signal_seq=int(info.get("signal_seq", 0)),
                            from_snapshot=True,
                        )
                    vol_ev = None
                    if vol_snap is not None:
                        vol_ev, _ = self.avrcp.observe_volume(
                            did,
                            connection_epoch=conn_epoch,
                            raw_volume=vol_snap.get("raw_volume"),
                            available=bool(vol_snap.get("available")),
                            signal_seq=int(vol_snap.get("signal_seq", 0)),
                            from_snapshot=True,
                        )
                    self._emit(did, "device.connected", self._public(rec))
                    if bat_update is not None and "battery" in rec.enabled_features:
                        self._emit(did, "battery.changed", bat_update)
                    if vol_ev is not None and "avrcp" in rec.enabled_features:
                        self._emit(did, "avrcp.volume_changed", vol_ev)
                if "avrcp" in enabled_features:
                    self._schedule_avrcp_sync(adapter_id)
                if "hid_input" in enabled_features:
                    self._sync_hid_backend()
        except (Exception, asyncio.CancelledError) as exc:
            if not saved:
                is_cancel = isinstance(exc, asyncio.CancelledError)
                code = (
                    "outcome_unknown"
                    if uncertain_pair
                    else exc.code
                    if isinstance(exc, Fault)
                    else "timeout"
                    if isinstance(exc, TimeoutError)
                    else "cancelled"
                    if is_cancel
                    else "storage_error"
                    if isinstance(exc, (sqlite3.Error, OSError))
                    else "pairing_rejected"
                )
                with suppress(sqlite3.Error, OSError):
                    with self.db:
                        self._finish_request(
                            rid, "cancelled" if is_cancel else "failed", code
                        )
                if made and not uncertain_pair:
                    bond_users = self.external_bond_users(adapter_id, address)
                    link_users = self.external_link_users(adapter_id, address)
                    if bond_users == set() and link_users == set():
                        with suppress(Exception):
                            await self.backend.remove_device(
                                adapter_id,
                                address,
                                can_remove=lambda: (
                                    self.external_bond_users(adapter_id, address)
                                    == set()
                                    and self.external_link_users(adapter_id, address)
                                    == set()
                                ),
                            )
        finally:
            self._ephemeral_pins.pop(jid, None)
            self._cancelled_jobs.discard(jid)
            self._reg_tasks.pop(jid, None)
            self._reg_targets.pop(jid, None)

    # Deletion

    async def delete(
        self,
        device_id: str,
        *,
        unpair: bool = False,
        confirm_shared: bool = False,
        request_id: str | None = None,
    ) -> dict:
        did = uuid(device_id)
        fp = (
            signature(
                {
                    "delete_device": did,
                    "unpair": unpair,
                    "confirm_shared": confirm_shared,
                }
            )
            if request_id
            else ""
        )
        if request_id:
            existing = self.request(request_id, fp)
            if existing is not None:
                return await self._resolve_existing(
                    request_id,
                    existing,
                    lambda res: {
                        "device_id": did,
                        "unpair_status": res.get("unpair_status", "not_requested"),
                    },
                )
        prev = self.db.execute(
            "SELECT result FROM device_removed WHERE device_id=?", (did,)
        ).fetchone()
        if prev:
            return json.loads(prev[0])
        rec = self._records.get(did)
        if rec is None:
            raise Fault("not_found", 404)
        require(did not in self._op_tasks, "busy", 409)
        task = asyncio.current_task()
        if task is not None:
            self._op_tasks[did] = task
        try:
            await self._cancel_reconnect_and_wait(rec)

            route_active = bool(
                rec.speaker_id and self.find_route_by_sid(rec.speaker_id) is not None
            )
            bond_users = self.external_bond_users(rec.adapter_id, rec.address)
            link_users = self._active_link_users(rec)
            affected: set[str] = set()
            if route_active:
                affected.add("audio_output")
            if bond_users is None or link_users is None:
                affected.add("unknown_shared")
            if bond_users:
                affected.update(bond_users)
            if link_users:
                affected.update(link_users)
            if affected and not confirm_shared:
                raise Fault(
                    "shared_device",
                    409,
                    recovery=(
                        f"Shared with {', '.join(sorted(affected))}. "
                        "Pass confirm_shared=true to remove only this device record."
                    ),
                )

            shared_for_bond = bool(
                route_active
                or bond_users is None
                or bond_users
                or link_users is None
                or link_users
            )
            unpair_status = (
                "not_requested"
                if not unpair
                else "shared_preserved"
                if shared_for_bond
                else "unknown"
                if rec.owned
                else "not_owned"
            )
            was_connected = rec.connected
            adapter_id, address = rec.adapter_id, rec.address
            result = {"device_id": did, "unpair_status": unpair_status}
            try:
                with self.db:
                    if request_id:
                        self._record_request(request_id, fp, "device_delete")
                    self.db.execute(
                        "INSERT INTO device_removed VALUES(?,?)",
                        (did, json.dumps(result)),
                    )
                    self.db.execute("DELETE FROM devices WHERE device_id=?", (did,))
            except (sqlite3.Error, OSError) as exc:
                raise _storage_fault(exc) from exc
            self._records.pop(did, None)
            self._by_key.pop(rec.device_key, None)
            self.battery.forget(did)
            self.avrcp.forget(did)
            self.hid.forget(did)
            rtask = self._restore_tasks.pop(did, None)
            if rtask and not rtask.done():
                rtask.cancel()
                with suppress(asyncio.CancelledError):
                    await asyncio.wait([rtask], timeout=5)
            active_ai_sid = self.audio_input.device_status(did).get("session_id")
            if isinstance(active_ai_sid, str):
                await self.audio_input.stop_session(active_ai_sid, reason="removed")
            else:
                self.audio_input.on_device_removed(did)
            self.profiles.forget(did)
            self._sync_hid_backend()
            self._schedule_avrcp_sync(adapter_id)
            if was_connected:
                self._emit(
                    did,
                    "device.disconnected",
                    {
                        "device_id": did,
                        "connection_epoch": rec.connection_epoch,
                        "reason": "removed",
                    },
                )
            if unpair_status == "unknown":
                try:
                    await self.backend.remove_device(
                        adapter_id,
                        address,
                        can_remove=lambda: self._can_remove_bond(adapter_id, address),
                    )
                    result["unpair_status"] = "succeeded"
                except Fault as exc:
                    result["unpair_status"] = (
                        "shared_preserved" if exc.code == "shared_device" else "failed"
                    )
                except Exception:
                    result["unpair_status"] = "failed"
                with suppress(sqlite3.Error, OSError):
                    with self.db:
                        self.db.execute(
                            "UPDATE device_removed SET result=? WHERE device_id=?",
                            (json.dumps(result), did),
                        )
            if request_id:
                with suppress(sqlite3.Error, OSError):
                    with self.db:
                        self._finish_request(
                            request_id,
                            "succeeded",
                            unpair_status=result["unpair_status"],
                        )
            return result
        finally:
            if self._op_tasks.get(did) is task:
                self._op_tasks.pop(did, None)

    def _can_remove_bond(self, adapter_id: str, address: str) -> bool:
        return (
            not self.is_bond_shared(adapter_id, address)
            and self.external_bond_users(adapter_id, address) == set()
            and self.external_link_users(adapter_id, address) == set()
        )

    def _active_link_users(self, rec: _DeviceRecord) -> set[str] | None:
        link_users = self.external_link_users(rec.adapter_id, rec.address)
        extra: set[str] = set()
        if rec.device_id in self.audio_input.active_device_ids():
            extra.add("audio_input")
        if self.profiles.is_transitioning(rec.device_id):
            extra.add("profile_transition")
        if link_users is None:
            return (extra | {"unknown"}) if extra else None
        return set(link_users) | extra

    def _can_disconnect_link(self, adapter_id: str, address: str) -> bool:
        rec = self._find_by_addr(adapter_id, address)
        if rec is not None and (
            rec.device_id in self.audio_input.active_device_ids()
            or self.profiles.is_transitioning(rec.device_id)
        ):
            return False
        return self.external_link_users(adapter_id, address) == set()

    # Connect / Disconnect

    async def connect(self, device_id: str, body: dict) -> dict:
        rid = uuid(body["request_id"])
        fp = signature({"connect_device": device_id, "body": body})
        existing = self.request(rid, fp)
        if existing is not None:
            return await self._resolve_existing(
                rid, existing, lambda _res: self.get_device(device_id)
            )
        rec = self._records.get(uuid(device_id))
        if rec is None:
            raise Fault("not_found", 404)
        raw_features = body.get("features")
        if raw_features is None:
            non_audio = [f for f in rec.enabled_features if f != "audio_output"]
            if not non_audio and "audio_output" in rec.enabled_features:
                raise Fault(
                    "use_speaker_lease",
                    409,
                    recovery="Use POST /v1/leases for speaker audio output connections.",
                )
            features = non_audio
        else:
            features = _features_list(raw_features)
        if "audio_output" in features:
            raise Fault(
                "use_speaker_lease",
                409,
                recovery="Use POST /v1/leases for speaker audio output connections.",
            )
        require(rec.paired is not False, "bond_missing", 409)
        require(not self.is_maintenance(), "busy", 409)
        require(
            self.is_adapter_available(rec.adapter_id)
            and self.adapter_role(rec.adapter_id) != "disabled",
            "adapter_unavailable",
            409,
        )
        if rec.adapter_id in self._quarantined_adapters:
            raise Fault(
                "outcome_unknown",
                409,
                recovery="Adapter pairing state is uncertain. Wait for BlueZ restart or reboot before retrying.",
            )
        require(not self._adapter_busy_for_ops(rec.adapter_id), "busy", 409)
        require(rec.device_id not in self._op_tasks, "busy", 409)

        # Claim device op slot BEFORE awaiting reconnect cancellation.
        task = asyncio.current_task()
        if task is not None:
            self._op_tasks[rec.device_id] = task
        fut: asyncio.Future | None = None
        try:
            await self._cancel_reconnect_and_wait(rec)
            # Write pending request BEFORE mutating in-memory ownership flags.
            try:
                with self.db:
                    self._record_request(
                        rid, fp, "device_connect", device_id=rec.device_id
                    )
            except (sqlite3.Error, OSError) as exc:
                raise _storage_fault(exc) from exc

            fut = asyncio.get_running_loop().create_future()
            fut.add_done_callback(
                lambda f: f.exception() if not f.cancelled() else None
            )
            self._inflight[rid] = fut
            rec.user_disconnected = False
            rec.explicit_hold = True

            def valid() -> bool:
                return (
                    self.has_session()
                    and not self.is_maintenance()
                    and self.is_adapter_available(rec.adapter_id)
                    and self.adapter_role(rec.adapter_id) != "disabled"
                    and not self._adapter_busy_for_ops(rec.adapter_id)
                    and not rec.user_disconnected
                    and rec.device_id in self._records
                )

            await self.backend.connect_device(rec.adapter_id, rec.address, valid)
            if not valid():
                if not rec.connected:
                    rec.explicit_hold = False
                raise Fault("cancelled", 409)
            was_connected = rec.connected
            rec.connected = True
            rec.state_seq += 1
            rec.uncertain_disconnect = False
            rec.reconnect_failures = 0
            rec.reconnect_state = "idle"
            if not was_connected or rec.connection_epoch is None:
                rec.connection_epoch = str(uuid4())
                self.battery.on_connected(rec.device_id, rec.connection_epoch)
                self.avrcp.on_connected(rec.device_id, rec.connection_epoch)
                self.hid.on_connected(rec.device_id, rec.connection_epoch)
                self._sync_hid_backend()
                vol_snap = self.backend.avrcp_volume_snapshot(
                    rec.adapter_id, rec.address
                )
                vol_ev = None
                if vol_snap is not None:
                    vol_ev, _ = self.avrcp.observe_volume(
                        rec.device_id,
                        connection_epoch=rec.connection_epoch,
                        raw_volume=vol_snap.get("raw_volume"),
                        available=bool(vol_snap.get("available")),
                        signal_seq=int(vol_snap.get("signal_seq", 0)),
                        from_snapshot=True,
                    )
                    if (
                        vol_ev
                        and vol_ev["available"]
                        and "avrcp" not in rec.capabilities
                    ):
                        rec.capabilities = sorted({*rec.capabilities, "avrcp"})
                self._emit(rec.device_id, "device.connected", self._public(rec))
                if vol_ev is not None and "avrcp" in rec.enabled_features:
                    self._emit(rec.device_id, "avrcp.volume_changed", vol_ev)
            with self.db:
                self._finish_request(rid, "succeeded", device_id=rec.device_id)
            result = self._public(rec)
            if not fut.done():
                fut.set_result(result)
            return result
        except TimeoutError:
            if fut is not None:
                with suppress(sqlite3.Error, OSError):
                    with self.db:
                        self._finish_request(rid, "failed", "timeout")
                err = Fault("timeout", 409)
                if not fut.done():
                    fut.set_exception(err)
                raise err from None
            raise Fault("timeout", 409) from None
        except Fault as exc:
            if fut is not None:
                if not rec.connected:
                    rec.explicit_hold = False
                with suppress(sqlite3.Error, OSError):
                    with self.db:
                        self._finish_request(rid, "failed", exc.code)
                if not fut.done():
                    fut.set_exception(exc)
            raise
        except asyncio.CancelledError:
            if fut is not None:
                if not rec.connected:
                    rec.explicit_hold = False
                with suppress(sqlite3.Error, OSError):
                    with self.db:
                        self._finish_request(rid, "cancelled", "cancelled")
                if not fut.done():
                    fut.set_exception(Fault("cancelled", 409))
            raise
        except (sqlite3.Error, OSError) as exc:
            err = _storage_fault(exc)
            if fut is not None and not fut.done():
                fut.set_exception(err)
            raise err from exc
        except Exception as exc:
            if fut is not None:
                if not rec.connected:
                    rec.explicit_hold = False
                with suppress(sqlite3.Error, OSError):
                    with self.db:
                        self._finish_request(rid, "failed", "disconnected")
                err = Fault("disconnected", 409)
                if not fut.done():
                    fut.set_exception(err)
                raise err from exc
            raise Fault("disconnected", 409) from exc
        finally:
            self._inflight.pop(rid, None)
            if self._op_tasks.get(rec.device_id) is task:
                self._op_tasks.pop(rec.device_id, None)

    async def disconnect(self, device_id: str, body: dict) -> dict:
        rid = uuid(body["request_id"])
        fp = signature({"disconnect_device": device_id, "body": body})
        existing = self.request(rid, fp)
        if existing is not None:
            return await self._resolve_existing(
                rid, existing, lambda _res: self.get_device(device_id)
            )
        rec = self._records.get(uuid(device_id))
        if rec is None:
            raise Fault("not_found", 404)
        require(rec.device_id not in self._op_tasks, "busy", 409)

        # Claim device op slot synchronously BEFORE awaiting reconnect cancellation
        # so tick() cannot spawn a new reconnect while cancelling the old one.
        task = asyncio.current_task()
        if task is not None:
            self._op_tasks[rec.device_id] = task
        fut: asyncio.Future | None = None
        try:
            link_users = self._active_link_users(rec)
            if link_users is None or bool(link_users):
                names = ", ".join(sorted(link_users)) if link_users else "unknown"
                try:
                    with self.db:
                        self._record_request(
                            rid, fp, "device_disconnect", device_id=rec.device_id
                        )
                        self._finish_request(rid, "failed", "device_in_use")
                except (sqlite3.Error, OSError) as exc:
                    raise _storage_fault(exc) from exc
                await self._cancel_reconnect_and_wait(rec)
                rec.user_disconnected = True
                rec.explicit_hold = False
                rec.reconnect_state = "idle"
                rec.next_attempt_at = 0.0
                raise Fault(
                    "device_in_use",
                    409,
                    recovery=f"Link is in use by: {names}. Stop active features and retry.",
                )

            require(not self.is_maintenance(), "busy", 409)
            if rec.adapter_id in self._quarantined_adapters:
                raise Fault(
                    "outcome_unknown",
                    409,
                    recovery="Adapter pairing state is uncertain. Wait for BlueZ restart or reboot before retrying.",
                )
            require(not self._adapter_busy_for_ops(rec.adapter_id), "busy", 409)

            await self._cancel_reconnect_and_wait(rec)
            # Write pending request BEFORE mutating in-memory ownership flags.
            try:
                with self.db:
                    self._record_request(
                        rid, fp, "device_disconnect", device_id=rec.device_id
                    )
            except (sqlite3.Error, OSError) as exc:
                raise _storage_fault(exc) from exc

            fut = asyncio.get_running_loop().create_future()
            fut.add_done_callback(
                lambda f: f.exception() if not f.cancelled() else None
            )
            self._inflight[rid] = fut
            rec.user_disconnected = True
            rec.explicit_hold = False
            rec.reconnect_state = "idle"
            rec.next_attempt_at = 0.0

            ok = await self.backend.disconnect_device(
                rec.adapter_id,
                rec.address,
                can_disconnect_link=lambda: self._can_disconnect_link(
                    rec.adapter_id, rec.address
                ),
            )
            if not ok:
                latest_users = self._active_link_users(rec)
                if latest_users is None or bool(latest_users):
                    names = (
                        ", ".join(sorted(latest_users)) if latest_users else "unknown"
                    )
                    with suppress(sqlite3.Error, OSError):
                        with self.db:
                            self._finish_request(rid, "failed", "device_in_use")
                    err = Fault(
                        "device_in_use",
                        409,
                        recovery=(
                            f"Link is in use by: {names}. Stop active features and retry."
                        ),
                    )
                    if not fut.done():
                        fut.set_exception(err)
                    raise err
                rec.uncertain_disconnect = True
                with suppress(sqlite3.Error, OSError):
                    with self.db:
                        self._finish_request(rid, "failed", "outcome_unknown")
                err = Fault("outcome_unknown", 409)
                if not fut.done():
                    fut.set_exception(err)
                raise err
            rec.uncertain_disconnect = False
            self._mark_disconnected(rec, reason="user_disconnect")
            with self.db:
                self._finish_request(rid, "succeeded", device_id=rec.device_id)
            result = self._public(rec)
            if not fut.done():
                fut.set_result(result)
            return result
        except TimeoutError:
            if fut is not None:
                rec.uncertain_disconnect = True
                with suppress(sqlite3.Error, OSError):
                    with self.db:
                        self._finish_request(rid, "failed", "outcome_unknown")
                err = Fault("outcome_unknown", 409)
                if not fut.done():
                    fut.set_exception(err)
                raise err from None
            raise Fault("outcome_unknown", 409) from None
        except Fault as exc:
            if fut is not None:
                if exc.code not in ("device_in_use", "bond_missing"):
                    rec.uncertain_disconnect = True
                with suppress(sqlite3.Error, OSError):
                    with self.db:
                        self._finish_request(rid, "failed", exc.code)
                if not fut.done():
                    fut.set_exception(exc)
            raise
        except asyncio.CancelledError:
            if fut is not None:
                rec.uncertain_disconnect = True
                with suppress(sqlite3.Error, OSError):
                    with self.db:
                        self._finish_request(rid, "cancelled", "cancelled")
                if not fut.done():
                    fut.set_exception(Fault("cancelled", 409))
            raise
        except (sqlite3.Error, OSError) as exc:
            err = _storage_fault(exc)
            if fut is not None and not fut.done():
                fut.set_exception(err)
            raise err from exc
        except Exception as exc:
            if fut is not None:
                rec.uncertain_disconnect = True
                with suppress(sqlite3.Error, OSError):
                    with self.db:
                        self._finish_request(rid, "failed", "outcome_unknown")
                err = Fault("outcome_unknown", 409)
                if not fut.done():
                    fut.set_exception(err)
                raise err from exc
            raise Fault("outcome_unknown", 409) from exc
        finally:
            self._inflight.pop(rid, None)
            if self._op_tasks.get(rec.device_id) is task:
                self._op_tasks.pop(rec.device_id, None)

    # Config update (persist before mutating memory)

    def update_config(self, device_id: str, body: dict) -> dict:
        rid = uuid(body["request_id"])
        rev = integer(body["config_revision"])
        did = uuid(device_id)
        enabled_features = _features_list(body["enabled_features"])
        reconnect_policy = body["reconnect_policy"]
        require(reconnect_policy in RECONNECT_POLICIES)
        if "input_allowlist" in body:
            input_allowlist = _allowlist(body["input_allowlist"])
        else:
            existing_rec = self._records.get(did)
            input_allowlist = list(existing_rec.input_allowlist) if existing_rec else []
        if "gesture_controls" in body:
            gesture_controls = _gesture_controls(
                body["gesture_controls"], input_allowlist
            )
        else:
            existing_rec = self._records.get(did)
            gesture_controls = (
                [c for c in existing_rec.gesture_controls if c in input_allowlist]
                if existing_rec
                else []
            )
        if "media_input_source" in body:
            media_input_source = body["media_input_source"]
            require(media_input_source in MEDIA_INPUT_SOURCES)
        else:
            existing_rec = self._records.get(did)
            media_input_source = (
                existing_rec.media_input_source if existing_rec else "avrcp"
            )
        if "same_headset_switching" in body:
            same_headset_switching = body["same_headset_switching"]
            require(type(same_headset_switching) is bool)
        else:
            existing_rec = self._records.get(did)
            same_headset_switching = (
                existing_rec.same_headset_switching if existing_rec else False
            )
        fp = signature({"config": did, "body": body})
        existing = self.request(rid, fp)
        if existing is not None:
            if existing.get("status") == "succeeded":
                return self.get_device(did)
            raise Fault(
                existing.get("error_code") or existing.get("status") or "failed", 409
            )
        rec = self._records.get(did)
        if rec is None:
            raise Fault("not_found", 404)
        interval = body.get("pointer_interval_ms", rec.pointer_interval_ms)
        require(type(interval) is int and 100 <= interval <= 5000)
        if rev == rec.config_revision:
            if (
                enabled_features == rec.enabled_features
                and reconnect_policy == rec.reconnect_policy
                and input_allowlist == rec.input_allowlist
                and gesture_controls == rec.gesture_controls
                and interval == rec.pointer_interval_ms
                and media_input_source == rec.media_input_source
                and same_headset_switching == rec.same_headset_switching
            ):
                try:
                    with self.db:
                        self._record_request(rid, fp, "device_config", device_id=did)
                        self._finish_request(rid, "succeeded", device_id=did)
                except (sqlite3.Error, OSError) as exc:
                    raise _storage_fault(exc) from exc
                return self._public(rec)
            raise Fault("stale_revision", 409)
        if rev < rec.config_revision:
            raise Fault("stale_revision", 409)

        # Build updated copy and write to SQLite before touching in-memory state.
        updated_body = {
            "device_name": rec.device_name,
            "display_name": rec.display_name,
            "enabled_features": enabled_features,
            "reconnect_policy": reconnect_policy,
            "input_allowlist": input_allowlist,
            "gesture_controls": gesture_controls,
            "pointer_interval_ms": interval,
            "media_input_source": media_input_source,
            "same_headset_switching": same_headset_switching,
            "capabilities": rec.capabilities,
            "uuids": rec.uuids,
            "device_info": rec.device_info,
            "paired": rec.paired,
            **self.profiles.serialize(rec.device_id),
        }
        try:
            with self.db:
                self._record_request(rid, fp, "device_config", device_id=rec.device_id)
                self.db.execute(
                    "UPDATE devices SET config_revision=?, body=? WHERE device_id=?",
                    (rev, json.dumps(updated_body), rec.device_id),
                )
                self._finish_request(rid, "succeeded", device_id=rec.device_id)
        except (sqlite3.Error, OSError) as exc:
            raise _storage_fault(exc) from exc

        avrcp_changed = ("avrcp" in rec.enabled_features) != (
            "avrcp" in enabled_features
        )
        hid_changed = ("hid_input" in rec.enabled_features) != (
            "hid_input" in enabled_features
        )
        ai_disabled = (
            "audio_input" in rec.enabled_features
            and "audio_input" not in enabled_features
        )
        switch_revoked = (
            rec.same_headset_switching
            and not same_headset_switching
            and self.profiles.is_transitioning(did)
        )
        source_changed = rec.media_input_source != media_input_source
        rec.config_revision = rev
        rec.enabled_features = enabled_features
        rec.reconnect_policy = reconnect_policy
        hid_changed |= ("rel_motion" in rec.input_allowlist) != (
            "rel_motion" in input_allowlist
        )
        rec.pointer_interval_ms = interval
        rec.input_allowlist = input_allowlist
        rec.gesture_controls = gesture_controls
        rec.media_input_source = media_input_source
        rec.same_headset_switching = same_headset_switching
        self.hid.on_config_changed(
            rec.device_id,
            enabled=("hid_input" in enabled_features),
            input_allowlist=input_allowlist,
            gesture_controls=gesture_controls,
        )
        if ai_disabled or switch_revoked:
            self.audio_input.on_device_disabled(rec.device_id)
        if hid_changed:
            self._sync_hid_backend()
        if source_changed and media_input_source != "avrcp":
            self.avrcp.set_attribution(
                rec.device_id,
                "unknown",
                "hid_media_owner" if media_input_source == "hid" else "disabled",
            )
        if reconnect_policy == "off":
            self._cancel_reconnect(rec)
            rec.reconnect_state = "idle"
            rec.reconnect_failures = 0
            rec.next_attempt_at = 0.0
        if avrcp_changed:
            self._schedule_avrcp_sync(rec.adapter_id)
        self._emit(rec.device_id, "device.capabilities_changed", self._public(rec))
        return self._public(rec)

    # Reconnect scheduler

    def _cancel_reconnect(self, rec: _DeviceRecord) -> asyncio.Task | None:
        task = self._reconnect_tasks.pop(rec.device_id, None)
        if task and not task.done():
            task.cancel()
            return task
        return None

    async def _cancel_reconnect_and_wait(self, rec: _DeviceRecord) -> None:
        task = self._cancel_reconnect(rec)
        if task is not None:
            with suppress(asyncio.CancelledError):
                await asyncio.wait([task], timeout=5)

    def _record_unexpected_disconnect(self, rec: _DeviceRecord) -> None:
        now = self.clock()
        rec.disconnect_times = [
            t for t in rec.disconnect_times if now - t < FLAP_WINDOW_S
        ]
        rec.disconnect_times.append(now)
        if len(rec.disconnect_times) >= FLAP_LIMIT:
            self._cancel_reconnect(rec)
            rec.reconnect_state = "paused_flapping"
            rec.next_attempt_at = 0.0
            return
        if rec.reconnect_policy == "auto" and not rec.user_disconnected:
            delay = RECONNECT_BACKOFF_S[
                min(rec.reconnect_failures, len(RECONNECT_BACKOFF_S) - 1)
            ]
            rec.reconnect_state = "scheduled"
            rec.next_attempt_at = now + delay

    def tick(self) -> None:
        self.hid.tick()
        if self.is_maintenance():
            self.audio_input.stop_all("maintenance")
        self.audio_input.tick()
        if not self.has_session():
            return
        now = self.clock()
        if (
            self.hid_backend is not None
            and now - self._last_hid_rescan >= HID_RESCAN_INTERVAL_S
            and any(
                rec.connected and "hid_input" in rec.enabled_features
                for rec in self._records.values()
            )
        ):
            self._last_hid_rescan = now
            self.hid_backend.rescan()
        for rec in list(self._records.values()):
            if (
                rec.reconnect_policy != "auto"
                or rec.paired is not True
                or rec.connected
                or rec.user_disconnected
                or rec.reconnect_state == "paused_flapping"
                or rec.device_id in self._op_tasks
                or rec.device_id in self._reconnect_tasks
            ):
                continue
            if (
                self.is_maintenance()
                or not self.is_adapter_available(rec.adapter_id)
                or self.adapter_role(rec.adapter_id) == "disabled"
                or rec.adapter_id in self._quarantined_adapters
                or self._adapter_busy_for_ops(rec.adapter_id)
            ):
                rec.reconnect_state = "deferred_busy"
                continue
            if rec.reconnect_state == "deferred_busy":
                # Preserve existing next_attempt_at so backoff is not bypassed.
                rec.reconnect_state = "scheduled"
            if rec.reconnect_state == "idle":
                rec.reconnect_state = "scheduled"
                rec.next_attempt_at = now
            if now >= rec.next_attempt_at:
                self._reconnect_tasks[rec.device_id] = asyncio.create_task(
                    self._reconnect_attempt(rec.device_id)
                )

    async def _reconnect_attempt(self, device_id: str) -> None:
        rec = self._records.get(device_id)
        if rec is None:
            return
        try:

            def valid() -> bool:
                return (
                    self.has_session()
                    and not self.is_maintenance()
                    and self.is_adapter_available(rec.adapter_id)
                    and self.adapter_role(rec.adapter_id) != "disabled"
                    and rec.adapter_id not in self._quarantined_adapters
                    and not self._adapter_busy_for_ops(rec.adapter_id)
                    and rec.reconnect_policy == "auto"
                    and not rec.user_disconnected
                    and rec.reconnect_state != "paused_flapping"
                    and rec.device_id not in self._op_tasks
                    and rec.device_id in self._records
                )

            if not valid():
                if rec.reconnect_policy == "auto" and not rec.user_disconnected:
                    rec.reconnect_state = "deferred_busy"
                return
            await self.backend.connect_device(rec.adapter_id, rec.address, valid)
            if not valid():
                if rec.reconnect_policy == "auto" and not rec.user_disconnected:
                    rec.reconnect_state = "deferred_busy"
                return
            if not rec.connected:
                rec.connected = True
                rec.state_seq += 1
                rec.connection_epoch = str(uuid4())
                self.battery.on_connected(rec.device_id, rec.connection_epoch)
                self.avrcp.on_connected(rec.device_id, rec.connection_epoch)
                self.hid.on_connected(rec.device_id, rec.connection_epoch)
                self._sync_hid_backend()
                self._emit(rec.device_id, "device.connected", self._public(rec))
            rec.reconnect_failures = 0
            rec.reconnect_state = "idle"
            rec.next_attempt_at = 0.0
        except asyncio.CancelledError:
            raise
        except (Fault, TimeoutError):
            if rec.reconnect_policy == "auto" and not rec.user_disconnected:
                if (
                    not self.has_session()
                    or self.is_maintenance()
                    or not self.is_adapter_available(rec.adapter_id)
                    or self.adapter_role(rec.adapter_id) == "disabled"
                    or rec.adapter_id in self._quarantined_adapters
                    or self._adapter_busy_for_ops(rec.adapter_id)
                ):
                    rec.reconnect_state = "deferred_busy"
                else:
                    rec.reconnect_failures += 1
                    delay = RECONNECT_BACKOFF_S[
                        min(rec.reconnect_failures - 1, len(RECONNECT_BACKOFF_S) - 1)
                    ]
                    rec.reconnect_state = "scheduled"
                    rec.next_attempt_at = self.clock() + delay
                    self._device_failure(rec, "reconnect", "connect_failed")
        finally:
            self._reconnect_tasks.pop(device_id, None)

    # AVRCP player reference counting

    def _adapter_needs_avrcp(self, adapter_id: str) -> bool:
        return self.has_session() and any(
            rec.adapter_id == adapter_id and "avrcp" in rec.enabled_features
            for rec in self._records.values()
        )

    def _device_failure(self, rec: _DeviceRecord, operation: str, code: str) -> None:
        rec.last_error = {"at": time.time(), "operation": operation, "code": code}
        self._emit(rec.device_id, "device.capabilities_changed", self._public(rec))

    def _avrcp_result(self, adapter_id: str, failed: bool) -> None:
        for rec in self._records.values():
            if rec.adapter_id != adapter_id:
                continue
            if failed and not rec.avrcp_failed and "avrcp" in rec.enabled_features:
                self._device_failure(rec, "avrcp", "avrcp_unavailable")
            rec.avrcp_failed = failed and "avrcp" in rec.enabled_features

    async def _sync_avrcp_registration(self, adapter_id: str) -> None:
        async with self._avrcp_lock:
            need = self._adapter_needs_avrcp(adapter_id)
            if need and adapter_id not in self._avrcp_registered:
                # Track dirty before awaiting so cancellation/timeout still cleans up.
                self._avrcp_dirty.add(adapter_id)
                try:
                    ok = await self.backend.register_avrcp_player(adapter_id)
                except Exception:
                    self._avrcp_result(adapter_id, True)
                    return
                self._avrcp_result(adapter_id, not ok)
                if not ok:
                    self._avrcp_dirty.discard(adapter_id)
                    return
                if self._adapter_needs_avrcp(adapter_id):
                    self._avrcp_dirty.discard(adapter_id)
                    self._avrcp_registered.add(adapter_id)
                else:
                    self._avrcp_registered.discard(adapter_id)
                    with suppress(Exception):
                        await self.backend.unregister_avrcp_player(adapter_id)
                        self._avrcp_dirty.discard(adapter_id)
            elif not need and (
                adapter_id in self._avrcp_registered or adapter_id in self._avrcp_dirty
            ):
                self._avrcp_registered.discard(adapter_id)
                self._avrcp_dirty.add(adapter_id)
                with suppress(Exception):
                    await self.backend.unregister_avrcp_player(adapter_id)
                    self._avrcp_dirty.discard(adapter_id)

    def _schedule_avrcp_sync(self, adapter_id: str) -> None:
        task = asyncio.create_task(self._sync_avrcp_registration(adapter_id))
        self._avrcp_tasks.add(task)
        task.add_done_callback(self._avrcp_tasks.discard)

    # Backend live signals & sync

    def _mark_disconnected(self, rec: _DeviceRecord, *, reason: str) -> None:
        was_connected = rec.connected
        old_epoch = rec.connection_epoch
        rec.connected = False
        rec.state_seq += 1
        rec.connection_epoch = None
        rec.explicit_hold = False
        bat_update = self.battery.on_disconnected(rec.device_id)
        vol_update = self.avrcp.on_disconnected(rec.device_id)
        self.hid.on_disconnected(rec.device_id, reason=reason)
        self.audio_input.on_device_disconnected(rec.device_id, reason=reason)
        self._sync_hid_backend()
        if was_connected:
            self._emit(
                rec.device_id,
                "device.disconnected",
                {
                    "device_id": rec.device_id,
                    "connection_epoch": old_epoch,
                    "reason": reason,
                },
            )
        if bat_update is not None and "battery" in rec.enabled_features:
            self._emit(rec.device_id, "battery.changed", bat_update)
        if vol_update is not None and "avrcp" in rec.enabled_features:
            self._emit(
                rec.device_id,
                "avrcp.volume_changed",
                {**vol_update, "source": "bluez_media_transport1", "echo": False},
            )

    def _on_backend_event(self, payload: dict) -> None:
        kind = payload.get("type")
        if kind == "bluez_restarted":
            self._quarantined_adapters.clear()
            self._avrcp_registered.clear()
            self._avrcp_dirty.clear()
            for item in self._records.values():
                item.state_seq += 1
                if item.connected:
                    self._mark_disconnected(item, reason="bluez_restarted")
            for did, bat in self.battery.on_bluez_restarted():
                target = self._records.get(did)
                if target and "battery" in target.enabled_features:
                    self._emit(did, "battery.changed", bat)
            for did, vol in self.avrcp.on_bluez_restarted():
                target = self._records.get(did)
                if target and "avrcp" in target.enabled_features:
                    self._emit(
                        did,
                        "avrcp.volume_changed",
                        {**vol, "source": "bluez_media_transport1", "echo": False},
                    )
            if self.has_session():
                adapters = {
                    rec.adapter_id
                    for rec in self._records.values()
                    if "avrcp" in rec.enabled_features
                }
                for aid in adapters:
                    self._schedule_avrcp_sync(aid)
            return
        if kind == "avrcp_command":
            command = str(payload.get("command") or "")
            verified = payload.get("verified_source") is True
            adapter_id = payload.get("adapter_id")
            address = payload.get("address")
            if verified and isinstance(adapter_id, str) and isinstance(address, str):
                rec = self._find_by_addr(adapter_id, address)
                if rec is not None:
                    self.observe_avrcp_command(
                        rec.device_id,
                        command=command,
                        connection_epoch=rec.connection_epoch,
                        verified_source=True,
                    )
                return
            # Unverified MPRIS command: update diagnostics only, emit zero commands.
            candidates = [
                r
                for r in self._records.values()
                if r.connected
                and "avrcp" in r.enabled_features
                and (not isinstance(adapter_id, str) or r.adapter_id == adapter_id)
            ]
            multiple = payload.get("multiple_candidates") is True or len(candidates) > 1
            for cand in candidates:
                _, changed = self.avrcp.handle_command(
                    cand.device_id,
                    command=command,
                    connection_epoch=cand.connection_epoch,
                    verified_source=False,
                    multiple_candidates=multiple,
                    media_input_source=cand.media_input_source,
                    enabled=True,
                )
                if changed:
                    self._emit(
                        cand.device_id,
                        "device.capabilities_changed",
                        self._public(cand),
                    )
            return
        adapter_id = payload.get("adapter_id")
        address = payload.get("address")
        if not isinstance(adapter_id, str) or not isinstance(address, str):
            return
        rec = self._find_by_addr(adapter_id, address)
        if rec is None:
            return
        if kind == "avrcp_transport_state":
            if rec.connected and "avrcp" in rec.enabled_features:
                report = self._volume_status(rec)
                if (
                    report["available"]
                    and report["connection_epoch"] == rec.connection_epoch
                ):
                    self._emit(
                        rec.device_id,
                        "avrcp.volume_changed",
                        {**report, "source": "bluez_media_transport1", "echo": False},
                    )
            return
        if kind == "avrcp_volume_changed":
            ev, _ = self.avrcp.observe_volume(
                rec.device_id,
                connection_epoch=rec.connection_epoch,
                raw_volume=payload.get("raw_volume"),
                muted=payload.get("muted"),
                available=bool(payload.get("available")),
                signal_seq=int(payload.get("signal_seq", 0)),
                from_snapshot=False,
            )
            if ev is not None:
                if ev["available"] and "avrcp" not in rec.capabilities:
                    rec.capabilities = sorted({*rec.capabilities, "avrcp"})
                    self._emit(
                        rec.device_id,
                        "device.capabilities_changed",
                        self._public(rec),
                    )
                if "avrcp" in rec.enabled_features:
                    self._emit(rec.device_id, "avrcp.volume_changed", ev)
            return
        if kind == "device_removed":
            rec.paired = False
            rec.state_seq += 1
            self._mark_disconnected(rec, reason="device_removed")
            return
        if kind == "battery_changed":
            bat_update = self.battery.observe(
                rec.device_id,
                connection_epoch=rec.connection_epoch,
                percentage=payload.get("percentage"),
                source=payload.get("source"),
                available=bool(payload.get("available")),
                signal_seq=int(payload.get("signal_seq", 0)),
                from_snapshot=False,
            )
            if bat_update is not None:
                if bat_update["available"] and "battery" not in rec.capabilities:
                    rec.capabilities = sorted({*rec.capabilities, "battery"})
                    self._emit(
                        rec.device_id,
                        "device.capabilities_changed",
                        self._public(rec),
                    )
                if "battery" in rec.enabled_features:
                    self._emit(rec.device_id, "battery.changed", bat_update)
            return
        if kind == "device_changed":
            old_caps = list(rec.capabilities)
            rec.state_seq += 1
            if "paired" in payload:
                rec.paired = bool(payload["paired"])
            if "uuids" in payload:
                rec.uuids = list(payload["uuids"])
            if payload.get("name"):
                rec.device_name = str(payload["name"])
            hid_avail = bool(
                self.hid_backend
                and self.hid_backend.status(rec.device_id).get("state") == "connected"
            )
            rec.capabilities = _capabilities_from_info(
                rec.uuids,
                battery_available=self.battery.get(rec.device_id)["available"],
                avrcp_volume_available=self.avrcp.get_volume(rec.device_id)[
                    "available"
                ],
                hid_available=hid_avail,
            )
            new_connected = bool(payload.get("connected", rec.connected))
            if new_connected and not rec.connected:
                self._cancel_reconnect(rec)
                rec.connected = True
                rec.connection_epoch = str(uuid4())
                rec.reconnect_failures = 0
                rec.reconnect_state = "idle"
                rec.next_attempt_at = 0.0
                self.battery.on_connected(rec.device_id, rec.connection_epoch)
                self.avrcp.on_connected(rec.device_id, rec.connection_epoch)
                self.hid.on_connected(rec.device_id, rec.connection_epoch)
                self._sync_hid_backend()
                vol_snap = self.backend.avrcp_volume_snapshot(
                    rec.adapter_id, rec.address
                )
                vol_ev = None
                if vol_snap is not None:
                    vol_ev, _ = self.avrcp.observe_volume(
                        rec.device_id,
                        connection_epoch=rec.connection_epoch,
                        raw_volume=vol_snap.get("raw_volume"),
                        available=bool(vol_snap.get("available")),
                        signal_seq=int(vol_snap.get("signal_seq", 0)),
                        from_snapshot=True,
                    )
                    if (
                        vol_ev
                        and vol_ev["available"]
                        and "avrcp" not in rec.capabilities
                    ):
                        rec.capabilities = sorted({*rec.capabilities, "avrcp"})
                self._emit(rec.device_id, "device.connected", self._public(rec))
                if vol_ev is not None and "avrcp" in rec.enabled_features:
                    self._emit(rec.device_id, "avrcp.volume_changed", vol_ev)
            elif not new_connected and rec.connected:
                self._mark_disconnected(rec, reason="link_lost")
                if not rec.user_disconnected:
                    self._record_unexpected_disconnect(rec)
            elif rec.capabilities != old_caps:
                self._emit(
                    rec.device_id, "device.capabilities_changed", self._public(rec)
                )

    # HID integration & single-input button learning

    def _sync_hid_backend(self) -> None:
        if self.hid_backend is None:
            return
        if not self.has_session():
            self.hid_backend.sync_approved([])
            return
        approved: list[dict] = []
        for rec in self._records.values():
            enabled = rec.connected and "hid_input" in rec.enabled_features
            adp_addr = (
                self.adapter_address(rec.adapter_id)
                if self.adapter_address is not None
                else None
            )
            if enabled and adp_addr:
                approved.append(
                    {
                        "device_id": rec.device_id,
                        "adapter_id": rec.adapter_id,
                        "adapter_address": adp_addr,
                        "address": rec.address,
                        "enabled": True,
                        "motion": "rel_motion" in rec.input_allowlist,
                    }
                )
        self.hid_backend.sync_approved(approved)

    def _emit_hid_input(self, device_id: str, data: dict) -> None:
        self._emit(device_id, "hid.input", data)

    def _emit_hid_learned(self, stream_id: str, device_id: str, data: dict) -> None:
        self._emit_to_stream(stream_id, device_id, "hid.learned", data)

    def _on_hid_event(self, payload: dict) -> None:
        kind = payload.get("type")
        did = payload.get("device_id")
        if not isinstance(did, str):
            return
        rec = self._records.get(did)
        if rec is None:
            return
        if kind == "hid_status":
            if payload.get("state") in {"unavailable", "permission_denied"}:
                self.hid.on_unavailable(did)
            if (
                payload.get("state") == "connected"
                and "hid_input" not in rec.capabilities
            ):
                rec.capabilities = sorted({*rec.capabilities, "hid_input"})
            self._emit(rec.device_id, "device.capabilities_changed", self._public(rec))
            return
        if kind == "hid_raw":
            self.observe_hid_raw(
                did,
                connection_epoch=rec.connection_epoch,
                event_type=int(payload.get("event_type", 0)),
                code=int(payload.get("code", 0)),
                value=int(payload.get("value", 0)),
                abs_range=payload.get("abs_range"),
            )

    def observe_hid_raw(
        self,
        device_id: str,
        *,
        connection_epoch: str | None,
        event_type: int,
        code: int,
        value: int,
        abs_range: tuple[int, int] | None = None,
    ) -> None:
        rec = self._records.get(device_id)
        if rec is None:
            return
        self.hid.handle_raw(
            device_id,
            connection_epoch=connection_epoch,
            event_type=event_type,
            code=code,
            value=value,
            abs_range=abs_range,
            enabled=("hid_input" in rec.enabled_features and rec.connected),
            input_allowlist=rec.input_allowlist,
            gesture_controls=rec.gesture_controls,
            media_input_source=rec.media_input_source,
            avrcp_enabled=("avrcp" in rec.enabled_features),
            pointer_interval_ms=rec.pointer_interval_ms,
        )

    def learn(self, device_id: str, body: dict) -> dict:
        did = uuid(device_id)
        rec = self._records.get(did)
        if rec is None:
            raise Fault("not_found", 404)
        action = body.get("action", "start")
        require(action in ("start", "cancel"))
        if action == "cancel":
            return self.cancel_learn(did)
        require(self.has_session(), "unauthorized", 401)
        require(rec.connected, "disconnected", 409)
        if "hid_input" not in rec.enabled_features:
            raise Fault(
                "unsupported_feature",
                409,
                recovery="Enable hid_input on this device before starting button learning.",
            )
        timeout_raw = body.get("timeout_s", DEFAULT_LEARN_TIMEOUT_S)
        require(
            isinstance(timeout_raw, (int, float)) and not isinstance(timeout_raw, bool)
        )
        timeout_s = float(timeout_raw)
        require(MIN_LEARN_TIMEOUT_S <= timeout_s <= MAX_LEARN_TIMEOUT_S)
        stream_id = body.get("stream_id")
        if stream_id is not None:
            require(isinstance(stream_id, str) and bool(stream_id))
            if not any(c.stream_id == stream_id for c in self._clients.values()):
                raise Fault(
                    "stream_not_found",
                    409,
                    recovery="Open GET /v1/devices/events and pass the active stream_id.",
                )
        elif len(self._clients) == 1:
            stream_id = next(iter(self._clients.values())).stream_id
        else:
            raise Fault(
                "requester_required",
                409,
                recovery="Provide stream_id from GET /v1/devices/events so learned input is delivered only to the requester.",
            )
        return self.hid.start_learn(
            did, requester_stream_id=stream_id, timeout_s=timeout_s
        )

    def cancel_learn(self, device_id: str) -> dict:
        did = uuid(device_id)
        rec = self._records.get(did)
        if rec is None:
            raise Fault("not_found", 404)
        cancelled = self.hid.cancel_learn(did, reason="cancelled")
        if cancelled is None:
            return {"device_id": did, "learn_id": None, "status": "idle"}
        return cancelled

    # HFP/HSP audio input capture sessions (S-D7, S-D8, S-D9)

    def finite_device_valid(
        self, lease: dict, device_id: str, epoch: str, *, output_ready: bool
    ) -> bool:
        """Verify an approved headset is still the lease's exact device."""
        rec = self._records.get(device_id)
        if not (
            rec
            and self.has_session()
            and not self.is_maintenance()
            and rec.connected
            and rec.connection_epoch == epoch
            and rec.device_key == lease.get("device_key")
            and rec.adapter_id == lease.get("adapter_id")
            and rec.speaker_id == lease.get("speaker_id")
            and rec.same_headset_switching
            and "audio_input" in rec.enabled_features
            and "audio_input" in rec.capabilities
        ):
            return False
        transition = self.profiles.get(device_id)
        if transition.state == "restore_failed":
            return False
        if output_ready:
            return bool(
                transition.state == "idle"
                and transition.output_ready
                and device_id not in self.audio_input.active_device_ids()
            )
        return True

    def finite_device_for_lease(self, lease: dict) -> bool:
        return any(
            rec.connection_epoch
            and self.finite_device_valid(
                lease, rec.device_id, rec.connection_epoch, output_ready=True
            )
            for rec in self._records.values()
        )

    def revoke_finite_capture(self, device_id: str) -> None:
        """Stop delivery immediately when the playback proof is superseded."""
        if device_id in self._finite_capture_proofs:
            self.audio_input.on_device_disconnected(device_id, "owner_changed")

    def _persist_transition(self, rec: _DeviceRecord) -> None:
        if self._records.get(rec.device_id) is not rec:
            return
        with suppress(sqlite3.Error, OSError):
            with self.db:
                self._save_record(rec)

    def _on_audio_input_started(self, device_id: str, session_id: str) -> None:
        rec = self._records.get(device_id)
        if rec is None:
            return
        st = self.profiles.get(device_id)
        if st.state == "preparing":
            self.profiles.mark_capturing(device_id, session_id)
            self._persist_transition(rec)
            self._emit(device_id, "device.capabilities_changed", self._public(rec))

    def _spawn_restore(self, device_id: str) -> asyncio.Task:
        existing = self._restore_tasks.get(device_id)
        if existing is not None and not existing.done():
            return existing
        task = asyncio.create_task(self._restore_after_transition(device_id))
        self._restore_tasks[device_id] = task

        def _cleanup_restore(t: asyncio.Task) -> None:
            if self._restore_tasks.get(device_id) is t:
                self._restore_tasks.pop(device_id, None)

        task.add_done_callback(_cleanup_restore)
        return task

    def _on_audio_input_finalized(
        self, device_id: str, session_id: str, _reason: str
    ) -> None:
        proof = self._finite_capture_proofs.pop(device_id, None)
        if proof and self.finite_capture_finalized:
            self.finite_capture_finalized(proof, session_id, _reason)
        rec = self._records.get(device_id)
        if rec is None:
            return
        st = self.profiles.get(device_id)
        if st.state in ("preparing", "capturing") and st.session_id == session_id:
            if st.changed_profile:
                self._spawn_restore(device_id)
            else:
                self.profiles.reset_idle(device_id, output_ready=False)
                self._persist_transition(rec)
                self._emit(device_id, "device.capabilities_changed", self._public(rec))

    async def _restore_after_transition(self, device_id: str) -> bool:
        rec = self._records.get(device_id)
        if rec is None:
            self.profiles.forget(device_id)
            return False
        if device_id in self._op_tasks:
            return False
        st = self.profiles.get(device_id)
        if not st.changed_profile:
            self.profiles.reset_idle(device_id, output_ready=st.output_ready)
            self._persist_transition(rec)
            self._emit(device_id, "device.capabilities_changed", self._public(rec))
            return True
        target = st.original_profile or A2DP_PROFILE
        self.profiles.mark_restoring(device_id)
        self._persist_transition(rec)
        self._emit(device_id, "device.capabilities_changed", self._public(rec))
        if self.profile_backend is None or not rec.connected:
            if self._records.get(device_id) is not rec:
                return False
            self.profiles.mark_restore_failed(device_id)
            self._persist_transition(rec)
            self._emit(device_id, "device.capabilities_changed", self._public(rec))
            return False
        try:
            # Skip redundant switch if pre-exec failure left output already ready.
            cur = await self.profile_backend.current_profile(
                rec.adapter_id, rec.address
            )
            if self._records.get(device_id) is not rec:
                return False
            if bool(cur.get("output_ready")):
                self.profiles.mark_restored(device_id, output_ready=True)
                self._persist_transition(rec)
                self._emit(device_id, "device.capabilities_changed", self._public(rec))
                return True
            res = await self.profile_backend.switch_profile(
                rec.adapter_id,
                rec.address,
                target,
                valid=lambda: (
                    self._records.get(device_id) is rec
                    and rec.connected
                    and not self.is_maintenance()
                ),
            )
            if self._records.get(device_id) is not rec:
                return False
            if bool(res.get("output_ready")):
                self.profiles.mark_restored(device_id, output_ready=True)
                self._persist_transition(rec)
                self._emit(device_id, "device.capabilities_changed", self._public(rec))
                return True
        except (Fault, TimeoutError, Exception):
            pass
        if self._records.get(device_id) is not rec:
            return False
        self.profiles.mark_restore_failed(device_id)
        self._persist_transition(rec)
        self._emit(device_id, "device.capabilities_changed", self._public(rec))
        return False

    async def restore_output(self, device_id: str, body: dict) -> dict:
        rid = uuid(body["request_id"])
        did = uuid(device_id)
        fp = signature({"restore_output": did, "body": body})
        existing = self.request(rid, fp)
        if existing is not None:
            return await self._resolve_existing(
                rid, existing, lambda _res: self.get_device(did)
            )
        require(self.has_session(), "unauthorized", 401)
        require(not self.is_maintenance(), "busy", 409)
        if self.profile_backend is None:
            raise Fault("unsupported_feature", 409)
        rec = self._records.get(did)
        if rec is None:
            raise Fault("not_found", 404)
        require(rec.connected, "disconnected", 409)
        require(
            did not in self.audio_input.active_device_ids()
            and did not in self._op_tasks
            and did not in self._restore_tasks,
            "busy",
            409,
        )
        st = self.profiles.get(did)
        require(st.state == "restore_failed", "invalid_state", 409)
        require(rec.adapter_id not in self.busy_adapters(), "busy", 409)
        require(not self.is_adapter_busy(rec.adapter_id), "busy", 409)

        task = asyncio.current_task()
        if task is not None:
            self._op_tasks[did] = task
        fut: asyncio.Future | None = None
        try:
            try:
                with self.db:
                    self._record_request(rid, fp, "restore_output", device_id=did)
            except (sqlite3.Error, OSError) as exc:
                raise _storage_fault(exc) from exc
            fut = asyncio.get_running_loop().create_future()
            fut.add_done_callback(
                lambda f: f.exception() if not f.cancelled() else None
            )
            self._inflight[rid] = fut
            target = st.original_profile or A2DP_PROFILE
            self.profiles.mark_restoring(did)
            self._persist_transition(rec)
            self._emit(did, "device.capabilities_changed", self._public(rec))
            res = await self.profile_backend.switch_profile(
                rec.adapter_id,
                rec.address,
                target,
                valid=lambda: (
                    self.has_session()
                    and not self.is_maintenance()
                    and self._records.get(did) is rec
                    and rec.connected
                ),
            )
            if self._records.get(did) is not rec:
                raise Fault("not_found", 404)
            if not bool(res.get("output_ready")):
                raise Fault("output_restore_failed", 409)
            self.profiles.mark_restored(did, output_ready=True)
            with self.db:
                self._save_record(rec)
                self._finish_request(rid, "succeeded", device_id=did)
            self._emit(did, "device.capabilities_changed", self._public(rec))
            public = self._public(rec)
            if not fut.done():
                fut.set_result(public)
            return public
        except TimeoutError:
            err = Fault(
                "outcome_unknown",
                409,
                recovery=self.profiles.get(did).recovery
                or "Profile switch timed out. Inspect device state and retry restore-output if needed.",
            )
            if self._records.get(did) is rec:
                self.profiles.mark_restore_failed(did, error_code="outcome_unknown")
                self._persist_transition(rec)
                self._emit(did, "device.capabilities_changed", self._public(rec))
            if fut is not None:
                with suppress(sqlite3.Error, OSError):
                    with self.db:
                        self._finish_request(rid, "unknown", "outcome_unknown")
                if not fut.done():
                    fut.set_exception(err)
            raise err from None
        except asyncio.CancelledError:
            if self._records.get(did) is rec:
                self.profiles.mark_restore_failed(did, error_code="cancelled")
                self._persist_transition(rec)
            if fut is not None:
                with suppress(sqlite3.Error, OSError):
                    with self.db:
                        self._finish_request(rid, "cancelled", "cancelled")
                if not fut.done():
                    fut.set_exception(Fault("cancelled", 409))
            raise
        except (Fault, Exception) as exc:
            code = exc.code if isinstance(exc, Fault) else "output_restore_failed"
            if code == "storage_error":
                err = exc if isinstance(exc, Fault) else _storage_fault(exc)
                if fut is not None and not fut.done():
                    fut.set_exception(err)
                raise err from exc
            if self._records.get(did) is rec:
                self.profiles.mark_restore_failed(
                    did,
                    error_code=(
                        code
                        if code
                        in ("outcome_unknown", "cancelled", "disconnected", "busy")
                        else "output_restore_failed"
                    ),
                )
                self._persist_transition(rec)
                self._emit(did, "device.capabilities_changed", self._public(rec))
            if code == "outcome_unknown":
                err = Fault(
                    "outcome_unknown",
                    409,
                    recovery=self.profiles.get(did).recovery
                    or "Profile switch timed out. Inspect device state and retry restore-output if needed.",
                )
                req_status = "unknown"
            elif code in ("cancelled", "disconnected", "busy", "not_found"):
                err = exc if isinstance(exc, Fault) else Fault(code, 409)
                req_status = "failed"
            else:
                err = Fault(
                    "output_restore_failed",
                    409,
                    recovery=self.profiles.get(did).recovery,
                )
                req_status = "failed"
            if fut is not None:
                with suppress(sqlite3.Error, OSError):
                    with self.db:
                        self._finish_request(rid, req_status, err.code)
                if not fut.done():
                    fut.set_exception(err)
            raise err from exc
        finally:
            if fut is not None and not fut.done():
                fut.cancel()
            self._inflight.pop(rid, None)
            if self._op_tasks.get(did) is task:
                self._op_tasks.pop(did, None)

    def _is_audio_input_valid(self, device_id: str, connection_epoch: str) -> bool:
        rec = self._records.get(device_id)
        return (
            self.has_session()
            and not self.is_maintenance()
            and rec is not None
            and rec.connected
            and rec.connection_epoch == connection_epoch
            and "audio_input" in rec.enabled_features
            and (
                device_id not in self._finite_capture_proofs
                or bool(
                    self.finite_capture_valid
                    and self.finite_capture_valid(
                        self._finite_capture_proofs[device_id], self._public(rec)
                    )
                )
            )
        )

    def cancel_missing_audio_input(self, body: dict) -> dict:
        """Fence a delayed create without touching any existing operation."""
        rid = uuid(body["request_id"])
        did = uuid(body["device_id"])
        fp = signature({"cancel_missing_audio_input": did})
        try:
            with self.db:
                existing = self.request(rid, fp)
                if existing is not None:
                    return existing
                self._record_request(rid, fp, "audio_input_session", device_id=did)
                return self._finish_request(
                    rid, "cancelled", "cancelled", request_id=rid
                )
        except sqlite3.IntegrityError as exc:
            raise Fault("request_conflict", 409) from exc
        except (sqlite3.Error, OSError) as exc:
            raise _storage_fault(exc) from exc

    async def create_audio_input_session(self, body: dict) -> dict:
        rid = uuid(body["request_id"])
        did = uuid(body["device_id"])
        max_raw = body.get("max_duration_s", DEFAULT_MAX_DURATION_S)
        require(isinstance(max_raw, (int, float)) and not isinstance(max_raw, bool))
        self.audio_input.validate_duration(max_raw)
        max_duration_s = float(max_raw)
        same_headset = body.get("same_headset", False)
        pause_confirmed = body.get("pause_confirmed", False)
        proof = body.get("playback_lease")
        require(type(same_headset) is bool and type(pause_confirmed) is bool)
        if proof is not None:
            require(same_headset and isinstance(proof, dict))
            require(set(proof) == {"lease_id", "generation", "command_seq"})
            uuid(proof["lease_id"])
            integer(proof["generation"])
            integer(proof["command_seq"])
        fp = signature({"audio_input_session": did, "body": body})
        existing = self.request(rid, fp)
        if existing is not None:
            if existing.get("status") == "succeeded":
                # Never persist or replay stream_token from SQLite.
                status = self.audio_input.device_status(did)
                session_id = existing.get("session_id")
                return {
                    "session_id": session_id,
                    "device_id": did,
                    "status": status["state"]
                    if status["session_id"] == session_id
                    else "stopped",
                }
            raise Fault(
                existing.get("error_code") or existing.get("status") or "failed", 409
            )
        require(self.has_session(), "unauthorized", 401)
        require(not self.is_maintenance(), "busy", 409)
        rec = self._records.get(did)
        if rec is None:
            raise Fault("not_found", 404)
        require(rec.connected and rec.connection_epoch is not None, "disconnected", 409)
        if "audio_input" not in rec.enabled_features:
            raise Fault(
                "unsupported_feature",
                409,
                recovery="Enable audio_input on this device before starting microphone capture.",
            )
        ts = self.profiles.get(did)
        if ts.state == "restore_failed":
            raise Fault("restore_failed", 409, recovery=ts.recovery)
        if self.profiles.is_transitioning(did):
            raise Fault("busy", 409)

        require(rec.adapter_id not in self.busy_adapters(), "busy", 409)
        assert rec.connection_epoch is not None
        # No await between lookup and reservation. A delayed cancellation
        # cannot replace this request while the profile is switching.
        try:
            with self.db:
                self._record_request(rid, fp, "audio_input_session", device_id=did)
        except sqlite3.IntegrityError as exc:
            raise Fault("request_conflict", 409) from exc
        except (sqlite3.Error, OSError) as exc:
            raise _storage_fault(exc) from exc
        epoch = rec.connection_epoch

        def capture_valid() -> bool:
            return (
                self._is_audio_input_valid(did, epoch)
                and (not same_headset or rec.same_headset_switching)
                and (
                    proof is None
                    or bool(
                        self.finite_capture_valid
                        and self.finite_capture_valid(proof, self._public(rec))
                    )
                )
            )

        res = None
        prepared = False
        try:
            if same_headset:
                if not rec.same_headset_switching:
                    raise Fault(
                        "same_headset_unsupported",
                        409,
                        recovery=(
                            "Enable same-headset switching in the device configuration before retrying."
                        ),
                    )
                if self.profile_backend is None or self.audio_input_backend is None:
                    raise Fault("source_unavailable", 409)
                if not pause_confirmed:
                    raise Fault(
                        "pause_not_confirmed",
                        409,
                        recovery="Confirm playback pause before switching the headset to HFP.",
                    )
                if proof is not None:
                    require(
                        capture_valid()
                        and self.finite_capture_admit is not None
                        and self.finite_capture_admit(proof, self._public(rec)),
                        "busy",
                        409,
                    )
                elif (
                    rec.speaker_id is not None
                    and self.is_speaker_playing(rec.speaker_id)
                ) or self.is_adapter_busy(rec.adapter_id):
                    raise Fault("busy", 409)
                # Claim preparing synchronously before any async profile switch.
                self.profiles.begin_prepare(did)
                prepared = True
                self._emit(did, "device.capabilities_changed", self._public(rec))
                cur = await self.profile_backend.current_profile(
                    rec.adapter_id, rec.address
                )
                if not capture_valid():
                    raise Fault("disconnected", 409)
                if not cur.get("input_ready"):
                    if (
                        not is_a2dp_profile(cur.get("profile"))
                        or cur.get("output_ready") is not True
                    ):
                        raise Fault(
                            "source_unavailable",
                            409,
                            recovery="Confirm the headset output is ready on A2DP, then retry.",
                        )
                    self.profiles.mark_profile_switched(
                        did, changed=True, original_profile=cur["profile"]
                    )
                    try:
                        with self.db:
                            self._save_record(rec)
                    except (sqlite3.Error, OSError) as exc:
                        self.profiles.reset_idle(did, output_ready=True)
                        prepared = False
                        self._emit(
                            did, "device.capabilities_changed", self._public(rec)
                        )
                        raise _storage_fault(exc) from exc
                    await self.profile_backend.switch_profile(
                        rec.adapter_id,
                        rec.address,
                        HFP_PROFILE,
                        valid=capture_valid,
                    )
                else:
                    self.profiles.mark_profile_switched(
                        did, changed=False, original_profile=cur.get("profile")
                    )
                    self._persist_transition(rec)
                if not capture_valid():
                    raise Fault("disconnected", 409)
            else:
                if (
                    rec.speaker_id is not None
                    and self.is_speaker_playing(rec.speaker_id)
                ) or self.is_adapter_busy(rec.adapter_id):
                    raise Fault(
                        "same_headset_unsupported",
                        409,
                        recovery=(
                            "Stop playback on this headset/adapter before starting microphone capture. "
                            "Release the playback lease before retrying."
                        ),
                    )
            res = await self.audio_input.create_session(
                device_id=rec.device_id,
                adapter_id=rec.adapter_id,
                address=rec.address,
                connection_epoch=epoch,
                max_duration_s=max_duration_s,
                is_valid=capture_valid,
            )
            if not same_headset and (
                (rec.speaker_id is not None and self.is_speaker_playing(rec.speaker_id))
                or self.is_adapter_busy(rec.adapter_id)
            ):
                self.audio_input.abort_waiting(res["session_id"])
                raise Fault(
                    "same_headset_unsupported",
                    409,
                    recovery=(
                        "Stop playback on this headset/adapter before starting microphone capture. "
                        "Release the playback lease before retrying."
                    ),
                )
            if proof is not None:
                self._finite_capture_proofs[did] = dict(proof)
            if prepared:
                self.profiles.bind_session(did, res["session_id"])
                self._persist_transition(rec)
            try:
                with self.db:
                    self._finish_request(
                        rid,
                        "succeeded",
                        device_id=rec.device_id,
                        session_id=res["session_id"],
                    )
            except (sqlite3.Error, OSError) as exc:
                raise _storage_fault(exc) from exc
            if proof is not None and self.finite_capture_created:
                self.finite_capture_created(proof, res["session_id"])
            prepared = False
            return res
        except BaseException as exc:
            if res is not None:
                self._finite_capture_proofs.pop(did, None)
                self.audio_input.abort_waiting(res["session_id"])
            # The stream token has not been returned. Preserve a successful
            # ledger entry if a post-commit callback failed.
            with suppress(sqlite3.Error, OSError), self.db:
                if (self.request(rid) or {}).get("status") == "pending":
                    self._finish_request(
                        rid,
                        "failed",
                        exc.code if isinstance(exc, Fault) else "cancelled",
                    )
            if prepared:
                restore_task = self._spawn_restore(did)
                if not isinstance(exc, asyncio.CancelledError):
                    with suppress(TimeoutError, Exception):
                        await asyncio.wait([restore_task], timeout=6)
            raise

    async def handle_audio_input_stream(
        self, r: web.Request, session_id: str, *, authorized: Callable[[], bool]
    ) -> web.StreamResponse:
        return await self.audio_input.handle_stream(
            r,
            session_id,
            authorized=authorized,
            is_valid=self._is_audio_input_valid,
        )

    async def stop_audio_input_session(
        self, session_id: str, *, reason: str = "stopped"
    ) -> dict:
        return await self.audio_input.stop_session(session_id, reason=reason)

    async def mute_audio_input_session(self, session_id: str, body: dict) -> dict:
        muted = body.get("muted", True)
        require(type(muted) is bool)
        return await self.audio_input.mute_session(session_id, muted=muted)

    def observe_avrcp_command(
        self,
        device_id: str,
        *,
        command: str,
        connection_epoch: str | None,
        verified_source: bool,
        session_player_conflict: bool = False,
        multiple_candidates: bool = False,
    ) -> dict | None:
        """Process a command through strict attribution checks; never runs MPV."""
        rec = self._records.get(device_id)
        if rec is None:
            return None
        ev, attr_changed = self.avrcp.handle_command(
            device_id,
            command=command,
            connection_epoch=connection_epoch,
            verified_source=verified_source,
            session_player_conflict=session_player_conflict,
            multiple_candidates=multiple_candidates,
            media_input_source=rec.media_input_source,
            enabled=("avrcp" in rec.enabled_features),
        )
        if attr_changed:
            self._emit(device_id, "device.capabilities_changed", self._public(rec))
        if ev is not None:
            self._emit(device_id, "avrcp.command", ev)
        return ev

    def _volume_status(self, rec: _DeviceRecord) -> dict:
        probe = getattr(self.backend, "can_write_device_volume", None)
        supported = bool(
            rec.connected
            and rec.connection_epoch
            and "avrcp" in rec.enabled_features
            and not self.profiles.is_transitioning(rec.device_id)
            and probe
            and probe(rec.adapter_id, rec.address)
        )
        self.avrcp.set_write_support(rec.device_id, supported)
        return self.avrcp.get_volume(rec.device_id)

    def device_volume_report(self, lease: dict, address: str) -> dict:
        rec = self._find_by_addr(lease["adapter_id"], address)
        if not rec or rec.device_key != lease["device_key"] or not rec.connected:
            return {}
        return self._volume_status(rec)

    def mark_mpv_volume(self, adapter: str, address: str) -> None:
        rec = self._find_by_addr(adapter, address)
        if rec:
            self.avrcp.mark_mpv(rec.device_id)

    async def set_device_volume(
        self, lease: dict, address: str, args: dict, valid: Callable[[], bool]
    ) -> None:
        adapter = lease["adapter_id"]
        rec = self._find_by_addr(adapter, address)
        if rec is None or rec.device_key != lease["device_key"]:
            raise Fault("route_mismatch", 412)
        did = rec.device_id
        epoch = args["connection_epoch"]

        def current() -> bool:
            return (
                valid()
                and self.has_session()
                and not self.is_maintenance()
                and self._records.get(did) is rec
                and rec.connected
                and rec.connection_epoch == epoch
                and rec.speaker_id in (None, lease["speaker_id"])
                and "avrcp" in rec.enabled_features
                and not self.profiles.is_transitioning(did)
            )

        require(current(), "route_mismatch", 412)
        status = self._volume_status(rec)
        require(status["connection_epoch"] == epoch, "route_mismatch", 412)
        raw = quantize_volume(args["volume"])
        selecting = status["volume_axis"] != "device"
        self.avrcp.can_switch_axis(
            did,
            target_axis="device",
            effective_volume_preserved=not selecting or raw == status["raw_volume"],
        )
        if selecting:
            # Selecting a control must never itself change either gain.
            self.avrcp.finish_write(did, epoch, raw)
            return
        writer = getattr(self.backend, "write_device_volume", None)
        if writer is None:
            raise Fault("volume_axis_locked", 409)

        def before_write() -> None:
            require(current(), "route_mismatch", 412)
            self.record_avrcp_target_volume(
                did, connection_epoch=epoch, volume=args["volume"]
            )

        actual = None
        try:
            readback = await writer(
                adapter, address, raw, valid=current, before_write=before_write
            )
            require(current(), "outcome_unknown", 409)
            require(
                type(readback) is int and 0 <= readback <= 127, "outcome_unknown", 409
            )
            actual = readback
        finally:
            self.avrcp.finish_write(did, epoch, actual)
        if actual != raw:
            raise Fault("volume_changed", 409)
        if lease.get("source") == "sendspin" and current():
            # AVRCP suppresses matching write echoes. Publish the confirmed value
            # for controllers that did not initiate the server-side adjustment.
            self._emit(
                did,
                "avrcp.volume_changed",
                {
                    **self._volume_status(rec),
                    "source": "bluez_media_transport1",
                    "echo": False,
                },
            )

    def record_avrcp_target_volume(
        self,
        device_id: str,
        *,
        connection_epoch: str | None,
        volume: float | None = None,
        muted: bool | None = None,
    ) -> None:
        """Record an outgoing target volume/mute for echo matching."""
        self.avrcp.record_outgoing_target(
            device_id,
            connection_epoch=connection_epoch,
            volume=volume,
            muted=muted,
        )

    def observe_avrcp_volume(
        self,
        device_id: str,
        *,
        connection_epoch: str | None,
        raw_volume: object,
        muted: object = None,
        available: bool,
        signal_seq: int,
        from_snapshot: bool = False,
    ) -> dict | None:
        """Apply a volume/mute observation and emit non-echo changes when enabled."""
        rec = self._records.get(device_id)
        if (
            rec is None
            or not rec.connected
            or rec.connection_epoch is None
            or connection_epoch != rec.connection_epoch
        ):
            return None
        ev, _ = self.avrcp.observe_volume(
            device_id,
            connection_epoch=connection_epoch,
            raw_volume=raw_volume,
            muted=muted,
            available=available,
            signal_seq=signal_seq,
            from_snapshot=from_snapshot,
        )
        if ev is not None and "avrcp" in rec.enabled_features:
            self._emit(device_id, "avrcp.volume_changed", ev)
        return ev

    def observe_battery_report(
        self,
        device_id: str,
        *,
        connection_epoch: str | None,
        percentage: object,
        source: str | None,
        available: bool,
        signal_seq: int,
        from_snapshot: bool = False,
    ) -> dict | None:
        """Apply an epoch-scoped battery observation and emit when visible."""
        rec = self._records.get(device_id)
        if (
            rec is None
            or not rec.connected
            or rec.connection_epoch is None
            or connection_epoch != rec.connection_epoch
        ):
            return None
        bat_update = self.battery.observe(
            device_id,
            connection_epoch=connection_epoch,
            percentage=percentage,
            source=source,
            available=available,
            signal_seq=signal_seq,
            from_snapshot=from_snapshot,
        )
        if bat_update is not None and "battery" in rec.enabled_features:
            self._emit(device_id, "battery.changed", bat_update)
        return bat_update

    async def sync(self, _adapters: dict[str, dict] | None = None) -> None:
        """Reconcile devices with BlueZ without turning lookup failures into unpair."""
        for rec in list(self._records.values()):
            before_seq = rec.state_seq
            try:
                info = await self.backend.inspect_device(rec.adapter_id, rec.address)
            except Exception:
                # Never treat lookup failure as unpaired or reset the adapter.
                continue
            if info is None:
                continue
            if rec.device_id not in self._records or rec.state_seq != before_seq:
                # Discard snapshots overtaken by newer live state signals.
                continue
            old_caps = list(rec.capabilities)
            old_info = dict(rec.device_info)
            new_paired = bool(info.get("paired"))
            new_uuids = list(info.get("uuids", []))
            new_name = str(info["name"]) if info.get("name") else rec.device_name
            merged_info = dict(rec.device_info)
            if raw_info := sanitize_device_info(info.get("device_info")):
                merged_info.update(raw_info)
            if merged_info != old_info:
                prev_info = rec.device_info
                prev_paired = rec.paired
                prev_uuids = rec.uuids
                prev_name = rec.device_name
                rec.device_info = merged_info
                rec.paired = new_paired
                rec.uuids = new_uuids
                rec.device_name = new_name
                try:
                    with self.db:
                        self._save_record(rec)
                except (sqlite3.Error, OSError):
                    rec.device_info = prev_info
                    rec.paired = prev_paired
                    rec.uuids = prev_uuids
                    rec.device_name = prev_name
                    continue
            else:
                rec.paired = new_paired
                rec.uuids = new_uuids
                rec.device_name = new_name
            new_connected = bool(info.get("connected"))
            if new_connected and not rec.connected:
                self._cancel_reconnect(rec)
                rec.connected = True
                rec.connection_epoch = str(uuid4())
                rec.reconnect_failures = 0
                rec.reconnect_state = "idle"
                rec.next_attempt_at = 0.0
                self.battery.on_connected(rec.device_id, rec.connection_epoch)
                self.avrcp.on_connected(rec.device_id, rec.connection_epoch)
                self.hid.on_connected(rec.device_id, rec.connection_epoch)
                self._sync_hid_backend()
                vol_snap = self.backend.avrcp_volume_snapshot(
                    rec.adapter_id, rec.address
                )
                vol_ev = None
                if vol_snap is not None:
                    vol_ev, _ = self.avrcp.observe_volume(
                        rec.device_id,
                        connection_epoch=rec.connection_epoch,
                        raw_volume=vol_snap.get("raw_volume"),
                        available=bool(vol_snap.get("available")),
                        signal_seq=int(vol_snap.get("signal_seq", 0)),
                        from_snapshot=True,
                    )
                    if (
                        vol_ev
                        and vol_ev["available"]
                        and "avrcp" not in rec.capabilities
                    ):
                        rec.capabilities = sorted({*rec.capabilities, "avrcp"})
                self._emit(rec.device_id, "device.connected", self._public(rec))
                if vol_ev is not None and "avrcp" in rec.enabled_features:
                    self._emit(rec.device_id, "avrcp.volume_changed", vol_ev)
            elif not new_connected and rec.connected:
                self._mark_disconnected(rec, reason="link_lost")
                if not rec.user_disconnected:
                    self._record_unexpected_disconnect(rec)
            bat_update = self.battery.observe(
                rec.device_id,
                connection_epoch=rec.connection_epoch,
                percentage=info.get("battery_percentage"),
                source=info.get("battery_source"),
                available=bool(info.get("battery_available")),
                signal_seq=int(info.get("signal_seq", 0)),
                from_snapshot=True,
            )
            vol_snap = self.backend.avrcp_volume_snapshot(rec.adapter_id, rec.address)
            vol_ev = None
            if vol_snap is not None:
                vol_ev, _ = self.avrcp.observe_volume(
                    rec.device_id,
                    connection_epoch=rec.connection_epoch,
                    raw_volume=vol_snap.get("raw_volume"),
                    available=bool(vol_snap.get("available")),
                    signal_seq=int(vol_snap.get("signal_seq", 0)),
                    from_snapshot=True,
                )
            hid_avail = bool(
                self.hid_backend
                and self.hid_backend.status(rec.device_id).get("state") == "connected"
            )
            rec.capabilities = _capabilities_from_info(
                rec.uuids,
                battery_available=self.battery.get(rec.device_id)["available"],
                avrcp_volume_available=self.avrcp.get_volume(rec.device_id)[
                    "available"
                ],
                hid_available=hid_avail,
            )
            if bat_update is not None and "battery" in rec.enabled_features:
                self._emit(rec.device_id, "battery.changed", bat_update)
            if vol_ev is not None and "avrcp" in rec.enabled_features:
                self._emit(rec.device_id, "avrcp.volume_changed", vol_ev)
            if rec.capabilities != old_caps or (
                rec.device_info != old_info and rec.connected
            ):
                self._emit(
                    rec.device_id, "device.capabilities_changed", self._public(rec)
                )
            cur_ts = self.profiles.get(rec.device_id)
            if self.profile_backend is not None and (
                cur_ts.needs_reconcile
                or (
                    cur_ts.state == "idle"
                    and not self.profiles.is_transitioning(rec.device_id)
                    and rec.device_id not in self._op_tasks
                    and rec.device_id not in self._restore_tasks
                    and rec.device_id not in self.audio_input.active_device_ids()
                    and rec.connected
                    and "audio_output" in rec.capabilities
                )
            ):
                was_needs_rec = cur_ts.needs_reconcile
                before_ts = cur_ts.state
                before_or = cur_ts.output_ready
                try:
                    prof = await self.profile_backend.current_profile(
                        rec.adapter_id, rec.address
                    )
                except Exception:
                    prof = {"output_ready": False}
                if (
                    self._records.get(rec.device_id) is not rec
                    or self.profiles.get(rec.device_id).state != before_ts
                    or (
                        not was_needs_rec
                        and self.profiles.is_transitioning(rec.device_id)
                    )
                    or rec.device_id in self._op_tasks
                    or rec.device_id in self._restore_tasks
                    or rec.device_id in self.audio_input.active_device_ids()
                ):
                    continue
                if was_needs_rec:
                    after_ts = self.profiles.reconcile_after_restart(
                        rec.device_id,
                        connected=rec.connected,
                        output_ready=bool(prof.get("output_ready")),
                    )
                else:
                    # In-process poll updates output_ready for idle devices only;
                    # never clears restore_failed without explicit restore-output.
                    after_ts = self.profiles.get(rec.device_id)
                    if after_ts.state == "idle":
                        after_ts.output_ready = bool(
                            rec.connected and prof.get("output_ready")
                        )
                if after_ts.state != before_ts or after_ts.output_ready != before_or:
                    self._persist_transition(rec)
                    self._emit(
                        rec.device_id,
                        "device.capabilities_changed",
                        self._public(rec),
                    )
            await self._sync_avrcp_registration(rec.adapter_id)

    # WebSocket event stream

    def _emit(self, device_id: str | None, event_type: str, data: dict) -> None:
        if (
            event_type == "avrcp.volume_changed"
            and device_id in self._records
            and device_id is not None
        ):
            state = self._volume_status(self._records[device_id])
            data = {
                **data,
                "write_enabled": state["write_enabled"],
                "volume_axis": state["volume_axis"],
            }
        dropped = False
        for ws, client in list(self._clients.items()):
            if len(client.queue) >= DEVICE_WS_QUEUE_SIZE:
                self._clients.pop(ws, None)
                asyncio.create_task(ws.close(code=1013))
                dropped = True
                continue
            client.sequence += 1
            client.queue.append(
                {
                    "stream_id": client.stream_id,
                    "sequence": client.sequence,
                    "device_id": device_id,
                    "type": event_type,
                    "data": data,
                }
            )
            client.wakeup.set()
        if dropped:
            self.hid.clear_all_pressed()

    def _emit_to_stream(
        self, stream_id: str, device_id: str | None, event_type: str, data: dict
    ) -> None:
        for ws, client in list(self._clients.items()):
            if client.stream_id != stream_id:
                continue
            if len(client.queue) >= DEVICE_WS_QUEUE_SIZE:
                self._clients.pop(ws, None)
                asyncio.create_task(ws.close(code=1013))
                self.hid.clear_all_pressed()
                return
            client.sequence += 1
            client.queue.append(
                {
                    "stream_id": client.stream_id,
                    "sequence": client.sequence,
                    "device_id": device_id,
                    "type": event_type,
                    "data": data,
                }
            )
            client.wakeup.set()
            return

    async def _send_loop(
        self, ws: web.WebSocketResponse, client: _DeviceClient
    ) -> None:
        try:
            while not ws.closed:
                while client.queue:
                    await ws.send_json(client.queue.popleft())
                client.wakeup.clear()
                if not client.queue:
                    await client.wakeup.wait()
        except (ConnectionError, RuntimeError):
            with suppress(Exception):
                await ws.close()

    async def handle_ws(
        self, r: web.Request, *, authorized: Callable[[], bool]
    ) -> web.StreamResponse:
        ws = web.WebSocketResponse(heartbeat=30, timeout=2)
        await ws.prepare(r)
        if not authorized() or not self.has_session():
            await ws.close(code=1008)
            return ws
        client = _DeviceClient(stream_id=str(uuid4()))
        client.sequence = 1
        client.queue.append(
            {
                "stream_id": client.stream_id,
                "sequence": 1,
                "device_id": None,
                "type": "device.snapshot",
                "data": self.list_devices(),
            }
        )
        client.wakeup.set()
        self.hid.clear_motion_windows()
        self._clients[ws] = client
        client.sender = asyncio.create_task(self._send_loop(ws, client))
        try:
            async for _ in ws:
                await ws.close(code=1008)
        finally:
            self._clients.pop(ws, None)
            self.hid.on_stream_closed(client.stream_id)
            if client.sender is not None:
                client.sender.cancel()
                await asyncio.gather(client.sender, return_exceptions=True)
        return ws

    # Session lifecycle

    async def on_session_change(self, *, authorized: bool) -> None:
        self._ephemeral_pins.clear()
        self._cancelled_jobs.update(self._reg_tasks.keys())
        self.hid.stop()
        stop_reason = "stopped" if authorized else "unauthorized"
        await self.audio_input.stop_all_wait(stop_reason)
        clients = tuple(self._clients)
        self._clients.clear()
        await asyncio.gather(
            *(ws.close(code=1008) for ws in clients), return_exceptions=True
        )
        await self._cancel_background()
        if not authorized:
            for rec in self._records.values():
                rec.explicit_hold = False
            if self.hid_backend is not None:
                self.hid_backend.sync_approved([])
            for aid in list(self._avrcp_registered | self._avrcp_dirty):
                self._avrcp_registered.discard(aid)
                with suppress(Exception):
                    await self.backend.unregister_avrcp_player(aid)
                    self._avrcp_dirty.discard(aid)

    async def revoke(self) -> None:
        await self.on_session_change(authorized=False)

    async def stop(self) -> None:
        self.backend.set_device_observer(None)
        if self.hid_backend is not None:
            self.hid_backend.set_observer(None)
        await self.on_session_change(authorized=False)
        if self.hid_backend is not None:
            self.hid_backend.close()

    async def _cancel_background(self) -> None:
        tasks = [
            *self._reg_tasks.values(),
            *self._reconnect_tasks.values(),
            *self._op_tasks.values(),
            *self._restore_tasks.values(),
            *self._avrcp_tasks,
        ]
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
