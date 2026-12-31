"""Optional BLE proxy coordinator with approval checks, atomic slots, and bounded queues.

All ownership, approval, and slot transitions occur synchronously on the
service event loop before awaiting the BLE backend. Never log raw BLE
addresses, raw advertisement bytes, GATT values, or credentials.
"""

import asyncio
import hashlib
import re
import sqlite3
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from uuid import uuid4

from aiohttp import web

from .ledger import Fault, require, uuid
from .runtime import BleBackend, Database

ROLES = ("audio_only", "ble_only", "dual", "disabled")
_ROLE_CAPS: dict[str, tuple[bool, bool]] = {
    "disabled": (False, False),
    "audio_only": (True, False),
    "ble_only": (False, True),
    "dual": (True, True),
}
_CAPS_ROLE: dict[tuple[bool, bool], str] = {v: k for k, v in _ROLE_CAPS.items()}


def _intersect_role(prev_role: str, new_role: str) -> str:
    """Return the permission intersection of two adapter roles (audio, ble)."""
    pa, pb = _ROLE_CAPS.get(prev_role, (False, False))
    na, nb = _ROLE_CAPS.get(new_role, (False, False))
    return _CAPS_ROLE[(pa and na, pb and nb)]


GATT_OPERATIONS = (
    "discover",
    "read",
    "write",
    "write_without_response",
    "notify",
    "indicate",
    "pair",
    "unpair",
    "clear_cache",
)
DISCONNECT_GRACE_S = 15
DEFAULT_SLOTS = 1
MAX_SLOTS = 8
MAX_WRITE_BYTES = 512
CONTROL_QUEUE_SIZE = 256
ADV_QUEUE_SIZE = 256
UNCLAIMED_TTL_S = 15.0
CONNECT_SETTLE_S = 35.0
MAX_CANCELLED_REQUESTS = 1024
MAX_HANDLE_MUTATING_REQUESTS = 4096
ADDRESS_RE = re.compile(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}")


@dataclass
class _BleClient:
    ctrl_q: deque[dict] = field(default_factory=deque)
    adv_q: deque[dict] = field(default_factory=deque)
    pending_dropped: dict[str, dict] = field(default_factory=dict)
    wakeup: asyncio.Event = field(default_factory=asyncio.Event)
    sender: asyncio.Task | None = None


def _norm_address(value: object) -> str:
    require(isinstance(value, str) and bool(ADDRESS_RE.fullmatch(value)))
    assert isinstance(value, str)
    return value.upper()


def _norm_address_type(value: object) -> str:
    if value is None:
        return "public"
    require(value in ("public", "random"))
    assert isinstance(value, str)
    return value


def _suffix(address: str) -> str:
    return address.upper()[-5:]


def _parse_hex(value: object) -> bytes:
    require(isinstance(value, str))
    assert isinstance(value, str)
    try:
        return bytes.fromhex(value)
    except ValueError as err:
        raise Fault("invalid_argument", 422) from err


def _check_uuid(value: object) -> str:
    require(isinstance(value, str))
    assert isinstance(value, str)
    return uuid(value)


def _positive_int(value: object) -> int:
    require(type(value) is int and value >= 0)
    assert isinstance(value, int)
    return value


class BleProxy:
    """Manages BLE config, remote scanners, bounded WS queues, and GATT handles."""

    def __init__(
        self,
        bridge_id: str,
        store: Database,
        backend: BleBackend,
        clock: Callable[[], float],
        *,
        is_route_device: Callable[[str, str], bool] | None = None,
        is_maintenance: Callable[[], bool] | None = None,
        has_session: Callable[[], bool] | None = None,
        disconnect_grace_s: float = DISCONNECT_GRACE_S,
        unclaimed_ttl_s: float = UNCLAIMED_TTL_S,
        connect_settle_s: float = CONNECT_SETTLE_S,
        max_mutating_requests: int = MAX_HANDLE_MUTATING_REQUESTS,
        verified_max_slots: int = MAX_SLOTS,
        epoch: str | None = None,
    ) -> None:
        self.bridge_id = bridge_id
        self.store = store
        self.backend = backend
        self.clock = clock
        self.epoch: str = epoch or str(uuid4())
        self.is_route_device = is_route_device or (lambda _a, _addr: False)
        self.is_maintenance = is_maintenance or (lambda: False)
        self.has_session = has_session
        self.disconnect_grace_s = disconnect_grace_s
        self.unclaimed_ttl_s = max(0.01, float(unclaimed_ttl_s))
        self.connect_settle_s = max(0.01, float(connect_settle_s))
        self.max_mutating_requests = max(1, int(max_mutating_requests))
        self.verified_max_slots = max(1, verified_max_slots)

        if hasattr(backend, "on_bond_lost"):
            backend.on_bond_lost = self.store.remove_ble_bond

        enabled, config = store.ble_config()
        self.enabled: bool = enabled
        self.config: dict[str, dict] = config if isinstance(config, dict) else {}
        self.generation: int = 1
        self.seq: int = 0
        self.adapter_info: dict[str, dict] = {}
        self.scanning: set[str] = set()
        self.scan_locks: dict[str, asyncio.Lock] = {}
        self.scan_seq: int = 0
        self.scan_tokens: dict[str, int] = {}
        self.scan_generations: dict[str, int] = {}
        self.scan_backend_sessions: dict[str, int] = {}
        self.backend_session: int = backend.scan_session()
        self.backend_bluez_gen: int = getattr(backend, "bluez_generation", lambda: 1)()
        self.starting_scans: dict[str, int] = {}
        self.scan_uncertain: set[str] = set()
        self.dropped: dict[str, int] = {}
        self.last_ad_at: dict[str, float] = {}
        self.adapter_errors: dict[str, str | None] = {}

        # Active and in-flight connection handles keyed by connection_handle.
        self.connections: dict[str, dict] = {}
        # Atomic slot accounting: adapter_id -> set of connection handles.
        self.scan_modes: dict[str, str] = {}
        self.windows: dict[str, asyncio.TimerHandle] = {}
        self.slot_targets: dict[str, str] = {}
        self.slots: dict[str, set[str]] = {}
        # Idempotency records: non-mutating/connect in self.requests;
        # mutating records live per-handle so reads cannot evict them.
        self.requests: dict[str, dict] = {}
        self.closed_mutating_requests: dict[str, dict] = {}
        self.inflight: dict[str, tuple[dict, asyncio.Future]] = {}
        self.quarantined: dict[str, dict] = {}
        self.unclaimed_timers: dict[str, asyncio.Task] = {}
        self.cancelled_requests: dict[str, bool] = {}
        self.connect_tasks: dict[str, asyncio.Task] = {}
        # Dedicated BLE WebSocket clients with bounded deques and wakeup event.
        self.clients: dict[web.WebSocketResponse, _BleClient] = {}
        self.closing: dict[str, asyncio.Task[bool]] = {}
        self.closing_adapters: dict[str, str] = {}
        self.grace_task: asyncio.Task | None = None
        self.cleanup_task: asyncio.Task | None = None
        self.grace_expired = False
        self.revoked = False
        self.awaiting_resync = bool(self.enabled)
        self.closed = False

    def _session_active(self) -> bool:
        return not self.revoked and (
            bool(self.has_session()) if self.has_session is not None else True
        )

    def _adapter_cfg(self, adapter_id: str) -> dict:
        raw = self.config.get(adapter_id)
        if not isinstance(raw, dict):
            return {
                "role": "audio_only",
                "scan_mode": "active",
                "connect_enabled": False,
                "max_slots": DEFAULT_SLOTS,
                "approved_devices": [],
            }
        return {
            "role": raw.get("role", "audio_only")
            if raw.get("role") in ROLES
            else "audio_only",
            "scan_mode": raw.get("scan_mode", "active"),
            "connect_enabled": bool(raw.get("connect_enabled", False)),
            "max_slots": min(
                max(1, int(raw.get("max_slots", DEFAULT_SLOTS))),
                self.verified_max_slots,
            ),
            "allow_all": raw.get("allow_all") is True,
            "approved_devices": list(raw.get("approved_devices", [])),
        }

    def adapter_role(self, adapter_id: str) -> str:
        if not self.enabled:
            return "audio_only"
        return self._adapter_cfg(adapter_id)["role"]

    def audio_allowed(self, adapter_id: str) -> bool:
        return self.adapter_role(adapter_id) in ("audio_only", "dual")

    def is_shared(self, adapter_id: str, address: str) -> bool:
        target = address.upper()
        return any(
            c["adapter_id"] == adapter_id and c["address"] == target
            for c in (*self.connections.values(), *self.quarantined.values())
        )

    def _slots_total(self, adapter_id: str) -> int:
        return self._adapter_cfg(adapter_id)["max_slots"]

    def _approved_set(self, adapter_id: str) -> set[tuple[str, str]]:
        return {
            (entry["address"].upper(), entry.get("address_type", "public"))
            for entry in self._adapter_cfg(adapter_id)["approved_devices"]
            if isinstance(entry, dict) and isinstance(entry.get("address"), str)
        }

    def _allowed(self, aid: str, address: str, kind: str) -> bool:
        cfg = self._adapter_cfg(aid)
        return cfg["connect_enabled"] and (
            cfg.get("allow_all") is True or (address, kind) in self._approved_set(aid)
        )

    def _source(self, adapter_id: str | None = None) -> str:
        if adapter_id:
            return f"bluadio:{self.bridge_id}:{adapter_id}"
        return f"bluadio:{self.bridge_id}"

    def _make_event(self, kind: str, data: dict, adapter_id: str | None = None) -> dict:
        self.seq += 1
        return {
            "source": self._source(adapter_id),
            "generation": self.generation,
            "seq": self.seq,
            "type": kind,
            "data": data,
        }

    def _emit_control(
        self, kind: str, data: dict, adapter_id: str | None = None
    ) -> None:
        msg = self._make_event(kind, data, adapter_id)
        for ws, client in list(self.clients.items()):
            if len(client.ctrl_q) >= CONTROL_QUEUE_SIZE:
                self._drop_client(ws, 1013)
            else:
                client.ctrl_q.append(msg)
                client.wakeup.set()

    def _emit_ad(self, adapter_id: str, payload: dict) -> None:
        if (
            not self.enabled
            or not self._session_active()
            or adapter_id not in self.scanning
        ):
            return
        observed_at = payload.get("observed_at", self.clock())
        self.last_ad_at[adapter_id] = observed_at
        addr = payload["address"].upper()
        addr_type = payload.get("address_type", "public")
        cfg = self._adapter_cfg(adapter_id)
        ad_connectable = bool(
            cfg["connect_enabled"]
            and cfg["role"] in ("ble_only", "dual")
            and self._allowed(adapter_id, addr, addr_type)
        )
        msg = self._make_event(
            "ble.advertisement",
            {
                "adapter_id": adapter_id,
                "observed_age_ms": max(0, int((self.clock() - observed_at) * 1000)),
                "_observed_at": observed_at,
                "address": payload["address"],
                "address_type": addr_type,
                "rssi": payload.get("rssi", -127),
                "name": payload.get("name"),
                "tx_power": payload.get("tx_power"),
                "service_uuids": list(payload.get("service_uuids", [])),
                "service_data": dict(payload.get("service_data", {})),
                "manufacturer_data": dict(payload.get("manufacturer_data", {})),
                "raw": payload.get("raw"),
                "connectable": ad_connectable,
            },
            adapter_id,
        )
        for _ws, client in list(self.clients.items()):
            if len(client.adv_q) >= ADV_QUEUE_SIZE:
                self.dropped[adapter_id] = self.dropped.get(adapter_id, 0) + 1
                total_dropped = self.dropped[adapter_id]
                pending = client.pending_dropped.get(adapter_id)
                if pending is not None:
                    pending["data"]["dropped_advertisements"] = total_dropped
                elif len(client.ctrl_q) < CONTROL_QUEUE_SIZE:
                    dropped_msg = self._make_event(
                        "ble.dropped",
                        {
                            "adapter_id": adapter_id,
                            "dropped_advertisements": total_dropped,
                        },
                        adapter_id,
                    )
                    client.pending_dropped[adapter_id] = dropped_msg
                    client.ctrl_q.append(dropped_msg)
                    client.wakeup.set()
            else:
                client.adv_q.append(msg)
                client.wakeup.set()

    def _drop_client(self, ws: web.WebSocketResponse, code: int) -> None:
        entry = self.clients.pop(ws, None)
        if entry and entry.sender is not None:
            entry.sender.cancel()
        asyncio.create_task(ws.close(code=code))

    def public_config(self) -> dict:
        adapters: dict[str, dict] = {}
        all_ids = set(self.config) | set(self.adapter_info)
        for aid in sorted(all_ids):
            cfg = self._adapter_cfg(aid)
            devices = cfg["approved_devices"]
            adapters[aid] = {
                "role": cfg["role"],
                "scan_mode": cfg["scan_mode"],
                "connect_enabled": cfg["connect_enabled"],
                "max_slots": cfg["max_slots"],
                "allow_all": cfg.get("allow_all", False),
                "approved_count": len(devices),
                "approved_suffixes": [
                    _suffix(d["address"])
                    for d in devices
                    if isinstance(d, dict) and d.get("address")
                ],
            }
        return {
            "version": 1,
            "enabled": self.enabled,
            "adapters": adapters,
        }

    def state(self) -> dict:
        now = self.clock()
        adapters = []
        for aid in sorted(self.adapter_info):
            info = self.adapter_info[aid]
            cfg = self._adapter_cfg(aid)
            role = cfg["role"]
            ble_active = (
                self.enabled
                and self._session_active()
                and not self.awaiting_resync
                and role in ("ble_only", "dual")
                and bool(info.get("available"))
                and bool(info.get("le_supported"))
                and not self.is_maintenance()
            )
            slots_total = cfg["max_slots"]
            active = len(self.slots.get(aid, set()))
            last_ad = self.last_ad_at.get(aid)
            adapters.append(
                {
                    "adapter_id": aid,
                    "name": info.get("name", "Bluetooth"),
                    "transport": info.get("transport", "unknown"),
                    "available": bool(info.get("available")),
                    "le_supported": bool(info.get("le_supported")),
                    "role": role,
                    "ble_enabled": ble_active,
                    "requested_mode": cfg["scan_mode"],
                    "scan_mode": self.scan_modes.get(aid, cfg["scan_mode"])
                    if (
                        aid in self.scanning
                        and self.scan_backend_sessions.get(aid)
                        == self.backend.scan_session()
                    )
                    else "none",
                    "supported_scan_modes": list(
                        info.get("supported_scan_modes")
                        or self.backend.supported_scan_modes(aid)
                    ),
                    "connect_enabled": bool(cfg["connect_enabled"]),
                    "connectable": bool(ble_active and cfg["connect_enabled"]),
                    "slots_total": slots_total,
                    "slots_free": 0
                    if self.awaiting_resync
                    else max(0, slots_total - active),
                    "active_connections": active,
                    "allow_all": cfg.get("allow_all", False),
                    "approved_count": len(cfg["approved_devices"]),
                    "gatt_operations": list(GATT_OPERATIONS),
                    "compatibility": "experimental",
                    "compatibility_note": "unverified",
                    "error_code": self.adapter_errors.get(aid)
                    or info.get("error_code"),
                    "dropped_advertisements": self.dropped.get(aid, 0),
                    "last_advertisement_age_s": round(max(0.0, now - last_ad), 3)
                    if last_ad is not None
                    else None,
                }
            )
        return {
            "version": 1,
            "enabled": self.enabled,
            "disconnect_grace_s": self.disconnect_grace_s,
            "generation": self.generation,
            "adapters": adapters,
        }

    def list_connections(self) -> dict:
        return {
            "generation": self.generation,
            "connections": [
                {
                    "connection_handle": h,
                    "request_id": c.get("request_id"),
                    "session_generation": c["generation"],
                    "adapter_id": c["adapter_id"],
                    "address_suffix": _suffix(c["address"]),
                    "connected": bool(c["connected"]),
                    "mtu": c["mtu"],
                    "paired": bool(c["paired"]),
                    "services_resolved": bool(c["services_resolved"]),
                    "services_changed": bool(c["services_changed"]),
                }
                for h, c in self.connections.items()
            ],
        }

    async def refresh_adapters(
        self, classic_adapters: dict[str, dict] | None = None
    ) -> None:
        # When BLE is disabled or the admin session is inactive/revoked,
        # do NOT open the BLE D-Bus connection or restart discovery.
        if not self.enabled or not self._session_active():
            if classic_adapters is not None:
                new_info = {}
                for aid, v in classic_adapters.items():
                    if aid.startswith("pw-"):
                        continue
                    new_info[aid] = {
                        "adapter_id": aid,
                        "name": v.get("name", "Bluetooth"),
                        "transport": v.get("transport", "unknown"),
                        "available": bool(v.get("available")),
                        "le_supported": True,
                        "supported_scan_modes": list(
                            self.backend.supported_scan_modes(aid)
                        ),
                        "error_code": v.get("error_code"),
                    }
                self.adapter_info = new_info
            return
        try:
            listed = await self.backend.adapters()
        except Exception:
            for aid in list(self.adapter_info):
                self.adapter_errors[aid] = "adapter_unavailable"
                await self._cleanup_adapter(aid, emit_error=True)
            return
        await self._sync_backend_session()
        new_map = {a["adapter_id"]: a for a in listed}
        removed = set(self.adapter_info) - set(new_map)
        self.adapter_info = new_map
        for aid in removed:
            self.adapter_errors[aid] = "adapter_unavailable"
            await self._cleanup_adapter(aid, emit_error=True)
            self.scan_uncertain.discard(aid)
            for h, q in list(self.quarantined.items()):
                if q["adapter_id"] == aid:
                    self.quarantined.pop(h, None)
                    self._release_slot(aid, h)
        for aid, info in new_map.items():
            if not info.get("available"):
                await self._cleanup_adapter(aid, emit_error=False)
            elif aid not in self.scan_uncertain:
                self.adapter_errors.pop(aid, None)
        for aid in list(self.scan_uncertain):
            if aid in new_map and new_map[aid].get("available"):
                await self._check_uncertain_scan(aid)
        for h, q in list(self.quarantined.items()):
            aid = q["adapter_id"]
            if aid in new_map and new_map[aid].get("available"):
                await self._check_quarantined_handle(h, aid, q["address"])
        await self._reconcile_scans()

    async def _sync_backend_session(self) -> None:
        current_bluez_gen = getattr(self.backend, "bluez_generation", lambda: 1)()
        if current_bluez_gen != self.backend_bluez_gen:
            self.backend_bluez_gen = current_bluez_gen
            # Real BlueZ daemon restart cleared kernel/daemon connection state.
            for h, q in list(self.quarantined.items()):
                self.quarantined.pop(h, None)
                self._release_slot(q["adapter_id"], h)
        current_session = self.backend.scan_session()
        if current_session == self.backend_session:
            return
        self.backend_session = current_session
        for aid in list(self.scanning | self.scan_uncertain):
            async with self._scan_lock(aid):
                if self.scan_backend_sessions.get(aid) != current_session:
                    self.scanning.discard(aid)
                    self.scan_generations.pop(aid, None)
                    self.scan_tokens.pop(aid, None)
                    self.scan_backend_sessions.pop(aid, None)
                    self.scan_uncertain.discard(aid)
                    if self.adapter_errors.get(aid) == "outcome_unknown":
                        self.adapter_errors.pop(aid, None)

    def _scan_lock(self, adapter_id: str) -> asyncio.Lock:
        lock = self.scan_locks.get(adapter_id)
        if lock is None:
            lock = asyncio.Lock()
            self.scan_locks[adapter_id] = lock
        return lock

    async def _backend_stop_scan(self, adapter_id: str) -> bool:
        try:
            res = await self.backend.stop_scan(adapter_id)
        except Exception:
            return False
        return res is not False

    async def _check_uncertain_scan(self, adapter_id: str) -> bool:
        state: bool | None = None
        with suppress(Exception):
            state = await asyncio.wait_for(
                self.backend.is_discovering(adapter_id), timeout=5.0
            )
        if state is False:
            self.scan_uncertain.discard(adapter_id)
            if self.adapter_errors.get(adapter_id) == "outcome_unknown":
                self.adapter_errors.pop(adapter_id, None)
            return True
        return False

    def _scan_wanted(self, adapter_id: str, mode: str, *, expected_gen: int) -> bool:
        if (
            not self.enabled
            or not self._session_active()
            or self.awaiting_resync
            or self.grace_expired
            or self.is_maintenance()
            or self.closed
            or self.generation != expected_gen
            or adapter_id in self.scan_uncertain
        ):
            return False
        info = self.adapter_info.get(adapter_id)
        if not info or not info.get("available") or not info.get("le_supported"):
            return False
        cfg = self._adapter_cfg(adapter_id)
        return cfg["role"] in ("ble_only", "dual") and self._mode(adapter_id) == mode

    async def _stop_adapter_scan(
        self, adapter_id: str, *, max_gen: int | None = None
    ) -> None:
        async with self._scan_lock(adapter_id):
            active = adapter_id in self.scanning
            uncertain = adapter_id in self.scan_uncertain
            if not active and not uncertain:
                return
            if (
                active
                and max_gen is not None
                and self.scan_generations.get(adapter_id, 0) > max_gen
            ):
                return
            prev_sess = self.scan_backend_sessions.get(adapter_id)
            self.scanning.discard(adapter_id)
            self.scan_generations.pop(adapter_id, None)
            self.scan_tokens.pop(adapter_id, None)
            self.scan_backend_sessions.pop(adapter_id, None)
            if prev_sess is not None and prev_sess != self.backend.scan_session():
                self.scan_uncertain.discard(adapter_id)
                if self.adapter_errors.get(adapter_id) == "outcome_unknown":
                    self.adapter_errors.pop(adapter_id, None)
                return
            if await self._backend_stop_scan(adapter_id):
                self.scan_uncertain.discard(adapter_id)
                if self.adapter_errors.get(adapter_id) == "outcome_unknown":
                    self.adapter_errors.pop(adapter_id, None)
            else:
                self.scan_uncertain.add(adapter_id)
                self.adapter_errors[adapter_id] = "outcome_unknown"

    async def _start_adapter_scan(self, adapter_id: str, mode: str) -> None:
        self.starting_scans[adapter_id] = self.starting_scans.get(adapter_id, 0) + 1
        try:
            async with self._scan_lock(adapter_id):
                gen = self.generation
                sess = self.backend.scan_session()
                if adapter_id in self.scanning or adapter_id in self.scan_uncertain:
                    return
                if not self._scan_wanted(adapter_id, mode, expected_gen=gen):
                    return
                self.scan_seq += 1
                token = self.scan_seq

                def _observer(
                    payload: dict, adapter: str = adapter_id, tok: int = token
                ) -> None:
                    if self.scan_tokens.get(adapter) == tok:
                        self._emit_ad(adapter, payload)

                try:
                    await self.backend.start_scan(adapter_id, mode, _observer)
                except asyncio.CancelledError:
                    self.scan_uncertain.add(adapter_id)
                    self.adapter_errors[adapter_id] = "outcome_unknown"
                    self._emit_control(
                        "ble.error",
                        {
                            "adapter_id": adapter_id,
                            "error_code": "outcome_unknown",
                            "recoverable": True,
                        },
                        adapter_id,
                    )
                    raise
                except TimeoutError:
                    self.scan_uncertain.add(adapter_id)
                    self.adapter_errors[adapter_id] = "outcome_unknown"
                    self._emit_control(
                        "ble.error",
                        {
                            "adapter_id": adapter_id,
                            "error_code": "outcome_unknown",
                            "recoverable": True,
                        },
                        adapter_id,
                    )
                    return
                except Fault as err:
                    if err.code == "outcome_unknown":
                        self.scan_uncertain.add(adapter_id)
                        self.adapter_errors[adapter_id] = "outcome_unknown"
                        self._emit_control(
                            "ble.error",
                            {
                                "adapter_id": adapter_id,
                                "error_code": "outcome_unknown",
                                "recoverable": True,
                            },
                            adapter_id,
                        )
                        return
                    if self._scan_wanted(adapter_id, mode, expected_gen=gen):
                        self.adapter_errors[adapter_id] = "adapter_unavailable"
                        self._emit_control(
                            "ble.error",
                            {
                                "adapter_id": adapter_id,
                                "error_code": "adapter_unavailable",
                                "recoverable": True,
                            },
                            adapter_id,
                        )
                    return
                except Exception:
                    if self._scan_wanted(adapter_id, mode, expected_gen=gen):
                        self.adapter_errors[adapter_id] = "adapter_unavailable"
                        self._emit_control(
                            "ble.error",
                            {
                                "adapter_id": adapter_id,
                                "error_code": "adapter_unavailable",
                                "recoverable": True,
                            },
                            adapter_id,
                        )
                    return
                # If the backend session reset while awaiting start_scan, do not stop
                # the new session or claim the stale start is active.
                if self.backend.scan_session() != sess:
                    return
                # Re-validate after awaiting start_scan while holding the per-adapter lock
                # so no newer session can have started on this adapter yet.
                if not self._scan_wanted(adapter_id, mode, expected_gen=gen):
                    if not await self._backend_stop_scan(adapter_id):
                        self.scan_uncertain.add(adapter_id)
                        self.adapter_errors[adapter_id] = "outcome_unknown"
                    return
                self.scan_modes[adapter_id] = mode
                self.scanning.add(adapter_id)
                self.scan_generations[adapter_id] = gen
                self.scan_tokens[adapter_id] = token
                self.scan_backend_sessions[adapter_id] = sess
                self.adapter_errors.pop(adapter_id, None)
        finally:
            remaining = self.starting_scans.get(adapter_id, 1) - 1
            if remaining <= 0:
                self.starting_scans.pop(adapter_id, None)
            else:
                self.starting_scans[adapter_id] = remaining

    def _mode(self, aid: str) -> str:
        requested = self._adapter_cfg(aid)["scan_mode"]
        if requested != "auto":
            return requested
        if aid in self.windows or "passive" not in self.backend.supported_scan_modes(
            aid
        ):
            return "active"
        return "passive"

    async def active_window(self, body: dict) -> dict:
        """HA schedules auto scans. Always restore passive locally even if HA exits."""
        aid = body.get("adapter_id")
        duration = body.get("duration", 0)
        require(
            isinstance(aid, str)
            and type(duration) in (float, int)
            and 0 < duration <= 300
        )
        if (
            aid not in self.scanning
            or self._adapter_cfg(aid)["scan_mode"] != "auto"
            or aid in self.windows
            or self._mode(aid) != "passive"
        ):
            return {"active": False}

        def restore():
            self.windows.pop(aid, None)
            if not self.closed:
                asyncio.create_task(self._reconcile_scans())

        self.windows[aid] = asyncio.get_running_loop().call_later(duration, restore)
        await self._reconcile_scans()
        return {"active": aid in self.scanning and self.scan_modes.get(aid) == "active"}

    async def _reconcile_scans(self) -> None:
        await self._sync_backend_session()
        want: dict[str, str] = {}
        if (
            self.enabled
            and self._session_active()
            and not self.awaiting_resync
            and not self.grace_expired
            and not self.is_maintenance()
            and not self.closed
        ):
            for aid, info in self.adapter_info.items():
                cfg = self._adapter_cfg(aid)
                if (
                    cfg["role"] in ("ble_only", "dual")
                    and info.get("available")
                    and info.get("le_supported")
                ):
                    want[aid] = self._mode(aid)
        for aid in list(self.scanning):
            if (
                aid not in want
                or self.scan_modes.get(aid) != want[aid]
                or want[aid] not in self.backend.supported_scan_modes(aid)
            ):
                await self._stop_adapter_scan(aid, max_gen=self.generation)
        for aid, mode in want.items():
            if aid not in self.scanning:
                if mode not in self.backend.supported_scan_modes(aid):
                    self.adapter_errors[aid] = "unsupported_scan_mode"
                    continue
                await self._start_adapter_scan(aid, mode)
        if self.scanning and not self.clients and not self.grace_expired:
            self._schedule_grace()

    def _intersect_config(
        self, prev_config: dict[str, dict], new_config: dict[str, dict]
    ) -> dict[str, dict]:
        """Return strictly-narrowed permissions; never enable or expand grants."""
        narrowed: dict[str, dict] = {}
        for aid in set(prev_config) | set(new_config):
            prev = self._adapter_cfg(aid)
            new_raw = new_config.get(aid)
            if not isinstance(new_raw, dict):
                role = _intersect_role(prev["role"], "audio_only")
                if aid in prev_config or role != "audio_only":
                    narrowed[aid] = {
                        "role": role,
                        "scan_mode": prev["scan_mode"],
                        "connect_enabled": False,
                        "max_slots": prev["max_slots"],
                        "approved_devices": [],
                    }
                continue
            role = _intersect_role(prev["role"], new_raw["role"])
            if aid not in prev_config and role == "audio_only":
                continue
            ble_allowed = role in ("ble_only", "dual")
            connect_enabled = bool(
                ble_allowed and prev["connect_enabled"] and new_raw["connect_enabled"]
            )
            max_slots = min(prev["max_slots"], new_raw["max_slots"])
            new_approved = {
                (d["address"].upper(), d.get("address_type", "public"))
                for d in new_raw["approved_devices"]
                if isinstance(d, dict) and isinstance(d.get("address"), str)
            }
            approved_devices = (
                [
                    d
                    for d in prev["approved_devices"]
                    if isinstance(d, dict)
                    and isinstance(d.get("address"), str)
                    and (d["address"].upper(), d.get("address_type", "public"))
                    in new_approved
                ]
                if ble_allowed
                else []
            )
            narrowed[aid] = {
                "role": role,
                "scan_mode": prev["scan_mode"],
                "connect_enabled": connect_enabled,
                "max_slots": max_slots,
                "allow_all": bool(
                    connect_enabled
                    and prev.get("allow_all")
                    and new_raw.get("allow_all")
                ),
                "approved_devices": approved_devices,
            }
        return narrowed

    async def apply_config(
        self,
        body: dict,
        *,
        authorized: Callable[[], bool] | None = None,
    ) -> dict:
        enabled = body.get("enabled")
        require(type(enabled) is bool)
        adapters_in = body.get("adapters", self.config)
        require(isinstance(adapters_in, dict))
        # An inactive proxy has not yet opened its BLE bus. Probe only for
        # an explicit enable, never during disable or background discovery.
        if enabled and any(
            isinstance(v, dict) and v.get("scan_mode") == "passive"
            for v in adapters_in.values()
        ):
            if (
                self.closed
                or not self._session_active()
                or (authorized and not authorized())
            ):
                raise Fault("unauthorized", 401)
            await self.backend.adapters()
        normalized: dict[str, dict] = {}
        for aid, raw in adapters_in.items():
            require(isinstance(aid, str) and bool(aid))
            require(isinstance(raw, dict))
            role = raw.get("role", "audio_only")
            require(role in ROLES)
            scan_mode = raw.get("scan_mode", "active")
            supported = self.backend.supported_scan_modes(aid)
            if scan_mode not in ("active", "passive", "auto") or (
                enabled and scan_mode != "auto" and scan_mode not in supported
            ):
                raise Fault("unsupported_scan_mode", 422)
            connect_enabled = raw.get("connect_enabled", False)
            require(type(connect_enabled) is bool)
            max_slots = raw.get("max_slots", DEFAULT_SLOTS)
            require(
                type(max_slots) is int and 1 <= max_slots <= self.verified_max_slots
            )
            allow_all = raw.get("allow_all", False)
            require(type(allow_all) is bool)
            approved_raw = raw.get("approved_devices", [])
            require(isinstance(approved_raw, list) and len(approved_raw) <= 64)
            approved: list[dict] = []
            seen: set[tuple[str, str]] = set()
            for item in approved_raw:
                require(isinstance(item, dict))
                addr = _norm_address(item.get("address"))
                atype = _norm_address_type(item.get("address_type"))
                if (addr, atype) not in seen:
                    seen.add((addr, atype))
                    approved.append({"address": addr, "address_type": atype})
            normalized[aid] = {
                "role": role,
                "scan_mode": scan_mode,
                "connect_enabled": connect_enabled,
                "max_slots": max_slots,
                "allow_all": allow_all and connect_enabled,
                "approved_devices": approved,
            }

        def _check_auth() -> None:
            if (
                (authorized is not None and not authorized())
                or not self._session_active()
                or self.closed
            ):
                raise Fault("unauthorized", 401)

        _check_auth()
        while (
            self.cleanup_task is not None
            and not self.cleanup_task.done()
            and self.cleanup_task is not asyncio.current_task()
        ):
            await self._wait_cleanup()
        # Re-check authorization synchronously after cleanup wait before any
        # persistence or memory state change.
        _check_auth()

        was_enabled = self.enabled
        prev_config = self.config
        new_enabled = bool(enabled)

        # Persist BEFORE enabling or expanding permissions in memory.
        try:
            self.store.save_ble_config(new_enabled, normalized)
        except (sqlite3.Error, OSError):
            # Fail closed on storage failure: apply restrictions/disable only,
            # never enable BLE, expand grants, or clear awaiting_resync.
            if not new_enabled:
                self.enabled = False
                for c in self.connections.values():
                    c["revoked"] = True
                self.generation += 1
                await self.cleanup_all(close_sockets=False)
            elif was_enabled:
                self.config = self._intersect_config(prev_config, normalized)
                revoked_handles: list[str] = []
                for h, c in list(self.connections.items()):
                    aid = c["adapter_id"]
                    cfg_now = self._adapter_cfg(aid)
                    still_ok = (
                        self.enabled
                        and cfg_now["role"] in ("ble_only", "dual")
                        and cfg_now["connect_enabled"]
                        and self._allowed(aid, c["address"], c["address_type"])
                    )
                    if not still_ok:
                        c["revoked"] = True
                        revoked_handles.append(h)
                for h in revoked_handles:
                    await self._close_handle(h)
                for aid in (
                    set(self.scanning) | set(self.starting_scans) | self.scan_uncertain
                ):
                    if self._adapter_cfg(aid)["role"] not in ("ble_only", "dual"):
                        await self._cleanup_adapter(aid, emit_error=False)
            raise Fault(
                "storage_error",
                503,
                retryable=True,
                recovery=(
                    "Check disk space, permissions, and filesystem writability for the "
                    "Bluadio state database, then retry saving the BLE configuration."
                ),
            ) from None

        for aid in list(self.windows):
            if not new_enabled or normalized.get(aid) != self.config.get(aid):
                self.windows.pop(aid).cancel()
        self.enabled = new_enabled
        self.config = normalized
        self.awaiting_resync = False

        # Synchronously revoke any existing handle whose authorization changed
        # BEFORE awaiting any backend I/O so concurrent GATT ops cannot slip through.
        revoked_handles = []
        for h, c in list(self.connections.items()):
            aid = c["adapter_id"]
            cfg_now = self._adapter_cfg(aid)
            still_ok = (
                self.enabled
                and cfg_now["role"] in ("ble_only", "dual")
                and cfg_now["connect_enabled"]
                and self._allowed(aid, c["address"], c["address_type"])
            )
            if not still_ok:
                c["revoked"] = True
                revoked_handles.append(h)
        for h in revoked_handles:
            await self._close_handle(h)

        if not self.enabled:
            self.grace_expired = False
            self.generation += 1
            await self.cleanup_all(close_sockets=False)
        else:
            self.grace_expired = False
            if not was_enabled:
                self.generation += 1
            config_gen = self.generation
            await self.refresh_adapters()
            if (
                not self.enabled
                or self.generation != config_gen
                or (authorized is not None and not authorized())
                or not self._session_active()
            ):
                return self.public_config()
            # Clean up any adapter disabled, switched to audio_only, or unapproved devices.
            for aid in (
                set(self.scanning)
                | set(self.starting_scans)
                | set(self.scan_uncertain)
                | set(self.slots)
            ):
                cfg = self._adapter_cfg(aid)
                if cfg["role"] not in ("ble_only", "dual"):
                    await self._cleanup_adapter(aid, emit_error=False)
                    continue
                if not cfg["connect_enabled"]:
                    for h, c in list(self.connections.items()):
                        if c["adapter_id"] == aid:
                            await self._close_handle(h)
                    continue
                for h, c in list(self.connections.items()):
                    if c["adapter_id"] == aid and not self._allowed(
                        aid, c["address"], c["address_type"]
                    ):
                        await self._close_handle(h)
            await self._reconcile_scans()
            if self.enabled and self.scanning and not self.clients:
                self._schedule_grace()
        return self.public_config()

    async def pause_for_maintenance(self) -> None:
        self.generation += 1
        await self.cleanup_all(close_sockets=False)

    async def _cleanup_adapter(self, adapter_id: str, *, emit_error: bool) -> None:
        if (
            adapter_id in self.scanning
            or adapter_id in self.starting_scans
            or adapter_id in self.scan_uncertain
        ):
            await self._stop_adapter_scan(adapter_id, max_gen=self.generation)
        for h, c in list(self.connections.items()):
            if c["adapter_id"] == adapter_id:
                await self._close_handle(h)
        for h, aid in list(self.closing_adapters.items()):
            if aid == adapter_id and (task := self.closing.get(h)) is not None:
                with suppress(Exception):
                    await asyncio.shield(task)
        if emit_error:
            self._emit_control(
                "ble.error",
                {
                    "adapter_id": adapter_id,
                    "error_code": "adapter_unavailable",
                    "recoverable": True,
                },
                adapter_id,
            )

    async def cleanup_all(self, *, close_sockets: bool) -> None:
        cleanup_gen = self.generation
        current = asyncio.current_task()
        for timer in self.windows.values():
            timer.cancel()
        self.windows.clear()
        if self.grace_task and self.grace_task is not current:
            self.grace_task.cancel()
            self.grace_task = None
        for h in list(self.unclaimed_timers):
            self._cancel_unclaimed_timer(h)
        dropped_clients: list[tuple[web.WebSocketResponse, _BleClient]] = []
        if close_sockets:
            for ws in list(self.clients):
                entry = self.clients.pop(ws, None)
                if entry is not None:
                    dropped_clients.append((ws, entry))
                    if entry.sender is not None:
                        entry.sender.cancel()
        for aid in list(self.scanning | set(self.starting_scans) | self.scan_uncertain):
            await self._stop_adapter_scan(aid, max_gen=cleanup_gen)
        for h in list(self.connections):
            await self._close_handle(h)
        # Wait for any already-running close tasks so quarantine/slot state settles.
        seen_closing: set[asyncio.Task[bool]] = set()
        while True:
            pending = [
                task for task in list(self.closing.values()) if task not in seen_closing
            ]
            if not pending:
                break
            seen_closing.update(pending)
            await asyncio.gather(
                *(asyncio.shield(task) for task in pending), return_exceptions=True
            )
        # Preserve closing and quarantined handles whose disconnect outcome is unknown.
        for aid in list(self.slots):
            kept = {
                h for h in self.slots[aid] if h in self.quarantined or h in self.closing
            }
            if kept:
                self.slots[aid] = kept
            else:
                self.slots.pop(aid, None)
        for h, q in self.quarantined.items():
            self.slots.setdefault(q["adapter_id"], set()).add(h)
        if dropped_clients:
            close_tasks = [ws.close(code=1008) for ws, _ in dropped_clients]
            sender_tasks = [
                entry.sender for _, entry in dropped_clients if entry.sender is not None
            ]
            await asyncio.gather(*close_tasks, *sender_tasks, return_exceptions=True)

    async def _run_session_cleanup(self, *, close_sockets: bool) -> None:
        await self._wait_cleanup()
        task = asyncio.create_task(self.cleanup_all(close_sockets=close_sockets))
        self.cleanup_task = task
        try:
            await asyncio.shield(task)
        finally:
            if self.cleanup_task is task:
                self.cleanup_task = None

    async def revoke(self) -> None:
        """Immediate cleanup on token revocation (no disconnect grace)."""
        self.revoked = True
        self.awaiting_resync = False
        self.grace_expired = False
        self.generation += 1
        await self._run_session_cleanup(close_sockets=True)

    async def on_session_change(self, *, authorized: bool = True) -> None:
        """Invalidate previous controller session's BLE WS, scans, and connections.

        When re-enrolled (authorized=True), keep scanning paused until the new
        controller confirms intent via PUT /v1/ble/config or /v1/ble/events so a
        pending offline disable from HA is always enforced first.
        """
        self.revoked = True
        self.awaiting_resync = False
        self.grace_expired = False
        self.generation += 1
        await self._run_session_cleanup(close_sockets=True)
        self.revoked = not authorized
        self.awaiting_resync = authorized

    async def stop(self) -> None:
        self.closed = True
        for h in list(self.unclaimed_timers):
            self._cancel_unclaimed_timer(h)
        await self._wait_cleanup()
        await self.cleanup_all(close_sockets=True)
        with suppress(Exception):
            await self.backend.close()

    def _schedule_grace(self) -> None:
        if (
            self.clients
            or not self.enabled
            or not self._session_active()
            or self.awaiting_resync
            or self.closed
        ):
            return
        if self.grace_task and not self.grace_task.done():
            return
        if self.cleanup_task and not self.cleanup_task.done():
            return

        async def _wait_grace() -> None:
            try:
                await asyncio.sleep(self.disconnect_grace_s)
                if not self.clients and not self.closed:
                    self.grace_expired = True
                    self.generation += 1
                    self._start_grace_cleanup()
            except asyncio.CancelledError:
                return
            finally:
                if self.grace_task is asyncio.current_task():
                    self.grace_task = None

        self.grace_task = asyncio.create_task(_wait_grace())

    def _start_grace_cleanup(self) -> None:
        if self.cleanup_task and not self.cleanup_task.done():
            return

        async def _run_cleanup() -> None:
            try:
                await self.cleanup_all(close_sockets=False)
            finally:
                if self.cleanup_task is asyncio.current_task():
                    self.cleanup_task = None

        self.cleanup_task = asyncio.create_task(_run_cleanup())

    async def _wait_cleanup(self) -> None:
        task = self.cleanup_task
        if task is not None and not task.done() and task is not asyncio.current_task():
            await asyncio.shield(task)

    def _cancel_grace(self) -> None:
        current = asyncio.current_task()
        if self.grace_task and self.grace_task is not current:
            self.grace_task.cancel()
            self.grace_task = None

    async def handle_ws(
        self,
        r: web.Request,
        *,
        authorized: Callable[[], bool] | None = None,
    ) -> web.WebSocketResponse:
        is_auth = authorized or (lambda: True)
        ws = web.WebSocketResponse(heartbeat=30, timeout=2)
        await ws.prepare(r)
        if not is_auth() or not self._session_active() or self.closed:
            await ws.close(code=1008)
            return ws
        self._cancel_grace()
        await self._wait_cleanup()
        if not is_auth() or not self._session_active() or self.closed:
            await ws.close(code=1008)
            return ws
        self.awaiting_resync = False
        if (
            self.enabled
            and not self.closed
            and (self.grace_expired or not self.scanning)
        ):
            self.grace_expired = False
            await self._reconcile_scans()
        # Final synchronous session check immediately before registering client.
        if not is_auth() or not self._session_active() or self.closed:
            await ws.close(code=1008)
            return ws
        client = _BleClient()
        snapshot = self._make_event(
            "ble.snapshot",
            {
                **self.state(),
                "connections": self.list_connections()["connections"],
            },
        )
        snapshot["seq"] = 0
        client.ctrl_q.append(snapshot)

        async def _sender() -> None:
            wire_seq = 0
            first = True
            try:
                while True:
                    if client.ctrl_q:
                        msg = client.ctrl_q.popleft()
                        if msg.get("type") == "ble.dropped":
                            aid = msg.get("data", {}).get("adapter_id")
                            if (
                                isinstance(aid, str)
                                and client.pending_dropped.get(aid) is msg
                            ):
                                client.pending_dropped.pop(aid, None)
                    elif client.adv_q:
                        msg = client.adv_q.popleft()
                    else:
                        client.wakeup.clear()
                        if client.ctrl_q or client.adv_q:
                            continue
                        await client.wakeup.wait()
                        continue
                    if first:
                        first = False
                        out = {**msg, "seq": 0}
                    else:
                        wire_seq += 1
                        out = {**msg, "seq": wire_seq}
                    if out.get("type") == "ble.advertisement":
                        data = out.get("data")
                        if isinstance(data, dict) and "_observed_at" in data:
                            obs = data["_observed_at"]
                            new_data = {
                                k: v for k, v in data.items() if k != "_observed_at"
                            }
                            new_data["observed_age_ms"] = max(
                                0, int((self.clock() - obs) * 1000)
                            )
                            out = {**out, "data": new_data}
                    await ws.send_json(out)
            except (ConnectionError, RuntimeError):
                await ws.close()

        client.sender = asyncio.create_task(_sender())
        self.clients[ws] = client
        self._cancel_grace()
        try:
            async for _ in ws:
                await ws.close(code=1008)
        finally:
            self.clients.pop(ws, None)
            if client.sender is not None:
                client.sender.cancel()
                await asyncio.gather(client.sender, return_exceptions=True)
            if self._session_active():
                self._schedule_grace()
        return ws

    def _begin_idempotent(
        self,
        rid: str,
        fingerprint: dict,
        *,
        mutating_store: dict[str, dict] | None = None,
    ) -> tuple[bool, dict | asyncio.Future | None]:
        existing = self._find_request_record(rid)
        if existing:
            if existing["fingerprint"] != fingerprint:
                raise Fault("request_conflict", 409)
            if existing["error"]:
                raise Fault(existing["error"], existing["status"])
            return True, existing["response"]
        inflight = self.inflight.get(rid)
        if inflight is not None:
            inflight_fp, fut = inflight
            if inflight_fp != fingerprint:
                raise Fault("request_conflict", 409)
            return False, fut
        if (
            mutating_store is not None
            and len(mutating_store) >= self.max_mutating_requests
        ):
            # Refuse new mutations safely instead of evicting prior dedupe records.
            raise Fault("stale_handle", 409)
        fut = asyncio.get_running_loop().create_future()
        self.inflight[rid] = (fingerprint, fut)
        return False, None

    def _finish_idempotent(
        self,
        rid: str,
        fingerprint: dict,
        *,
        response: dict | None = None,
        error: str | None = None,
        status: int = 200,
        mutating_store: dict[str, dict] | None = None,
    ) -> None:
        self._record_result(
            rid,
            fingerprint,
            response=response,
            error=error,
            status=status,
            mutating_store=mutating_store,
        )
        entry = self.inflight.pop(rid, None)
        if entry is None:
            return
        _fp, fut = entry
        if fut.done():
            return
        if error is not None:
            fut.set_exception(Fault(error, status))
            # Avoid "Future exception was never retrieved" when there are no waiters.
            fut.exception()
        else:
            fut.set_result(response)

    def _check_idempotency(self, rid: str, fingerprint: dict) -> dict | None:
        existing = self.requests.get(rid)
        if not existing:
            return None
        if existing["fingerprint"] != fingerprint:
            raise Fault("request_conflict", 409)
        if existing["error"]:
            raise Fault(existing["error"], existing["status"])
        return existing["response"]

    def _store_closed_mutation(self, rid: str, rec: dict) -> None:
        if (
            rid not in self.closed_mutating_requests
            and len(self.closed_mutating_requests) >= 1024
        ):
            evict_key = next(
                (
                    k
                    for k, v in self.closed_mutating_requests.items()
                    if v.get("error") != "outcome_unknown"
                ),
                None,
            )
            if evict_key is None:
                evict_key = next(iter(self.closed_mutating_requests))
            self.closed_mutating_requests.pop(evict_key, None)
        self.closed_mutating_requests[rid] = rec

    def _record_result(
        self,
        rid: str,
        fingerprint: dict,
        response: dict | None = None,
        error: str | None = None,
        status: int = 200,
        *,
        mutating_store: dict[str, dict] | None = None,
    ) -> None:
        record = {
            "fingerprint": fingerprint,
            "response": response,
            "error": error,
            "status": status,
        }
        if mutating_store is not None:
            mutating_store[rid] = record
            owner_handle = fingerprint.get("handle")
            cur = (
                self.connections.get(owner_handle)
                if isinstance(owner_handle, str)
                else None
            )
            if cur is None or cur.get("mutating_requests") is not mutating_store:
                self._store_closed_mutation(rid, record)
            return
        if len(self.requests) > 1024:
            oldest = next(iter(self.requests))
            self.requests.pop(oldest, None)
        self.requests[rid] = record

    def _archive_handle_mutations(self, conn: dict) -> None:
        for rid, rec in conn.get("mutating_requests", {}).items():
            self._store_closed_mutation(rid, rec)

    def _find_request_record(self, rid: str) -> dict | None:
        for c in self.connections.values():
            if (rec := c.get("mutating_requests", {}).get(rid)) is not None:
                return rec
        if (rec := self.closed_mutating_requests.get(rid)) is not None:
            return rec
        return self.requests.get(rid)

    def _get_handle(
        self, handle: str, generation: int, *, require_approved: bool = True
    ) -> dict:
        c = self.connections.get(handle)
        if not c or c["generation"] != generation or generation != self.generation:
            raise Fault("stale_handle", 409)
        if not require_approved:
            return c
        if not c.get("connected") or c.get("revoked") or c.get("cancelled"):
            raise Fault("stale_handle", 409)
        if (
            not self.enabled
            or not self._session_active()
            or self.awaiting_resync
            or self.closed
            or self.is_maintenance()
            or self.grace_expired
        ):
            raise Fault("ble_disabled", 409)
        cfg = self._adapter_cfg(c["adapter_id"])
        if cfg["role"] not in ("ble_only", "dual") or not cfg["connect_enabled"]:
            raise Fault("ble_disabled", 409)
        if not self._allowed(c["adapter_id"], c["address"], c["address_type"]):
            raise Fault("not_approved", 403)
        return c

    def _cancel_unclaimed_timer(self, handle: str) -> None:
        timer = self.unclaimed_timers.pop(handle, None)
        if timer is not None and not timer.done():
            timer.cancel()

    def _claim_handle(self, handle: str) -> None:
        c = self.connections.get(handle)
        if c is not None:
            c["claimed"] = True
        self._cancel_unclaimed_timer(handle)

    def _schedule_unclaimed_expiry(self, handle: str) -> None:
        self._cancel_unclaimed_timer(handle)

        async def _expire_unclaimed() -> None:
            try:
                await asyncio.sleep(self.unclaimed_ttl_s)
                c = self.connections.get(handle)
                if c is not None and not c.get("claimed"):
                    await self._close_handle(handle)
            except asyncio.CancelledError:
                return
            finally:
                if self.unclaimed_timers.get(handle) is asyncio.current_task():
                    self.unclaimed_timers.pop(handle, None)

        self.unclaimed_timers[handle] = asyncio.create_task(_expire_unclaimed())

    def _remember_cancelled(self, rid: str) -> None:
        if len(self.cancelled_requests) >= MAX_CANCELLED_REQUESTS:
            oldest = next(iter(self.cancelled_requests))
            self.cancelled_requests.pop(oldest, None)
        self.cancelled_requests[rid] = True

    def get_request(self, request_id: str) -> dict:
        rid = _check_uuid(request_id)
        if rid in self.inflight:
            fp, _fut = self.inflight[rid]
            return {
                "request_id": rid,
                "status": "pending",
                "op": fp.get("op"),
                "connection_handle": None,
                "error_code": None,
            }
        rec = self._find_request_record(rid)
        if rec is not None:
            resp = rec.get("response") or {}
            err = rec.get("error")
            if err == "cancelled":
                status = "cancelled"
            elif err == "outcome_unknown":
                status = "unknown"
            elif err:
                status = "failed"
            else:
                status = "succeeded"
            return {
                "request_id": rid,
                "status": status,
                "op": rec["fingerprint"].get("op"),
                "connection_handle": resp.get("connection_handle"),
                "error_code": err,
            }
        if rid in self.cancelled_requests:
            return {
                "request_id": rid,
                "status": "cancelled",
                "op": "connect",
                "connection_handle": None,
                "error_code": "cancelled",
            }
        raise Fault("not_found", 404)

    async def cancel_request(self, request_id: str) -> dict:
        rid = _check_uuid(request_id)
        self._remember_cancelled(rid)
        # Never cancel or re-execute mutating GATT ops (write/pair/unpair).
        existing = self._find_request_record(rid)
        if existing and existing["fingerprint"].get("op") != "connect":
            info = self.get_request(rid)
            return {**info, "disconnected": None}
        inflight_entry = self.inflight.get(rid)
        if inflight_entry and inflight_entry[0].get("op") != "connect":
            return {
                "request_id": rid,
                "status": "pending",
                "op": inflight_entry[0].get("op"),
                "connection_handle": None,
                "error_code": None,
                "disconnected": None,
            }

        target_handle: str | None = None
        for h, c in list(self.connections.items()):
            if c.get("request_id") == rid:
                c["cancelled"] = True
                target_handle = h
                break
        if target_handle is None and existing:
            resp = existing.get("response") or {}
            ch = resp.get("connection_handle")
            if isinstance(ch, str):
                target_handle = ch

        task = self.connect_tasks.get(rid)
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        disconnected: bool | None = True
        if target_handle is not None:
            if target_handle in self.connections:
                disconnected = await self._close_handle(target_handle)
            elif target_handle in self.closing:
                disconnected = await asyncio.shield(self.closing[target_handle])
            elif target_handle in self.quarantined:
                # Preserve R11/R14: never repeat Disconnect on a quarantined handle.
                disconnected = False
            else:
                disconnected = True
        elif rid not in self.requests and rid not in self.inflight:
            # Pre-arrival cancel recorded cleanly.
            return {
                "request_id": rid,
                "status": "cancelled",
                "op": "connect",
                "connection_handle": None,
                "error_code": "cancelled",
                "disconnected": True,
            }
        return {
            "request_id": rid,
            "status": "cancelled",
            "op": "connect",
            "connection_handle": target_handle,
            "error_code": "cancelled",
            "disconnected": disconnected,
        }

    def _reserve_slot(self, adapter_id: str, handle: str, address: str) -> None:
        used = self.slots.setdefault(adapter_id, set())
        if len(used) >= self._slots_total(adapter_id):
            raise Fault("slots_exhausted", 409)
        if any(self.slot_targets.get(h) == address for h in used):
            raise Fault("busy", 409)
        self.slot_targets[handle] = address
        used.add(handle)

    def _release_slot(self, adapter_id: str, handle: str) -> None:
        self.slot_targets.pop(handle, None)
        used = self.slots.get(adapter_id)
        if used:
            used.discard(handle)
            if not used:
                self.slots.pop(adapter_id, None)

    async def connect(self, body: dict) -> dict:
        rid = _check_uuid(body.get("request_id"))
        adapter_id = body.get("adapter_id")
        require(isinstance(adapter_id, str) and bool(adapter_id))
        assert isinstance(adapter_id, str)
        address = _norm_address(body.get("address"))
        addr_type = _norm_address_type(body.get("address_type"))
        timeout_s = body.get("timeout_s", 10)
        require(type(timeout_s) in (int, float) and 1 <= timeout_s <= 60)
        pair = body.get("pair", False)
        require(type(pair) is bool)

        fp = {
            "op": "connect",
            "adapter_id": adapter_id,
            "address": address,
            "address_type": addr_type,
            "pair": pair,
        }
        done, state_or_fut = self._begin_idempotent(rid, fp)
        if done:
            assert isinstance(state_or_fut, dict)
            return state_or_fut
        if isinstance(state_or_fut, asyncio.Future):
            return await asyncio.shield(state_or_fut)

        handle: str | None = None
        conn: dict | None = None
        cur_task = asyncio.current_task()
        if cur_task is not None:
            self.connect_tasks[rid] = cur_task
        try:
            # All guards checked synchronously on the event loop before any await.
            if rid in self.cancelled_requests:
                self._finish_idempotent(rid, fp, error="cancelled", status=409)
                raise Fault("cancelled", 409)
            if (
                not self.enabled
                or not self._session_active()
                or self.awaiting_resync
                or self.is_maintenance()
                or self.grace_expired
            ):
                self._finish_idempotent(rid, fp, error="ble_disabled", status=409)
                raise Fault("ble_disabled", 409)
            info = self.adapter_info.get(adapter_id)
            if not info or not info.get("available"):
                self._finish_idempotent(
                    rid, fp, error="adapter_unavailable", status=409
                )
                raise Fault("adapter_unavailable", 409)
            cfg = self._adapter_cfg(adapter_id)
            if cfg["role"] not in ("ble_only", "dual") or not cfg["connect_enabled"]:
                self._finish_idempotent(rid, fp, error="ble_disabled", status=409)
                raise Fault("ble_disabled", 409)
            if not self._allowed(adapter_id, address, addr_type):
                self._finish_idempotent(rid, fp, error="not_approved", status=403)
                raise Fault("not_approved", 403)
            if self.is_route_device(adapter_id, address):
                self._finish_idempotent(
                    rid, fp, error="dual_mode_unsupported", status=409
                )
                raise Fault("dual_mode_unsupported", 409)

            handle = str(uuid4())
            gen = self.generation
            try:
                self._reserve_slot(adapter_id, handle, address)
            except Fault as err:
                self._finish_idempotent(rid, fp, error=err.code, status=err.status)
                raise
            started_at = self.clock()
            conn = {
                "handle": handle,
                "request_id": rid,
                "generation": gen,
                "adapter_id": adapter_id,
                "address": address,
                "address_type": addr_type,
                "created_at": started_at,
                "claimed": False,
                "cancelled": False,
                "revoked": False,
                "connected": False,
                "connect_started": False,
                "connect_in_flight": False,
                "mtu": 23,
                "paired": False,
                "services_resolved": False,
                "services_changed": False,
                "notifying": set(),
                "mutating_requests": {},
                "known_paired_before": None,
            }
            self.connections[handle] = conn

            def _on_disc() -> None:
                self._cancel_unclaimed_timer(handle)
                cur = self.connections.pop(handle, None)
                if cur:
                    self._archive_handle_mutations(cur)
                    self._release_slot(adapter_id, handle)
                    self._emit_control(
                        "ble.connection",
                        {
                            "connection_handle": handle,
                            "session_generation": cur["generation"],
                            "adapter_id": adapter_id,
                            "connected": False,
                            "mtu": cur["mtu"],
                            "services_changed": False,
                        },
                        adapter_id,
                    )

            def _on_sc() -> None:
                cur = self.connections.get(handle)
                if cur:
                    cur["services_changed"] = True
                    self._emit_control(
                        "ble.connection",
                        {
                            "connection_handle": handle,
                            "session_generation": cur["generation"],
                            "adapter_id": adapter_id,
                            "connected": cur["connected"],
                            "mtu": cur["mtu"],
                            "services_changed": True,
                        },
                        adapter_id,
                    )

            def _connect_valid() -> bool:
                cur = self.connections.get(handle)
                cfg_now = self._adapter_cfg(adapter_id)
                return bool(
                    cur
                    and not cur.get("cancelled")
                    and not cur.get("revoked")
                    and rid not in self.cancelled_requests
                    and cur["generation"] == gen
                    and self.generation == gen
                    and self.enabled
                    and self._session_active()
                    and not self.awaiting_resync
                    and not self.closed
                    and not self.is_maintenance()
                    and not self.grace_expired
                    and cfg_now["role"] in ("ble_only", "dual")
                    and cfg_now["connect_enabled"]
                    and self._allowed(adapter_id, address, addr_type)
                )

            connect_returned = False
            async with asyncio.timeout(float(timeout_s)):
                if await self.backend.is_dual_mode(adapter_id, address):
                    raise Fault("dual_mode_unsupported", 409)
                known_paired = await self.backend.is_paired(adapter_id, address)
                conn["known_paired_before"] = known_paired
                if known_paired is False and self.store.has_ble_bond(
                    adapter_id, address
                ):
                    # External app removed the bond; drop stale ownership record.
                    self.store.remove_ble_bond(adapter_id, address)
                if not _connect_valid():
                    raise Fault("stale_handle", 409)
                conn["connect_started"] = True
                conn["connect_in_flight"] = True
                remaining = max(0.01, float(timeout_s) - (self.clock() - started_at))
                result = await self.backend.connect(
                    adapter_id,
                    address,
                    addr_type,
                    remaining,
                    pair,
                    _on_disc,
                    _on_sc,
                    valid=_connect_valid,
                )
                conn["connect_in_flight"] = False
                connect_returned = True
            if self.clock() - started_at > float(timeout_s):
                raise TimeoutError
            if not _connect_valid():
                if closing_task := self.closing.get(handle):
                    await asyncio.shield(closing_task)
                if handle in self.quarantined:
                    if connect_returned:
                        self.quarantined[handle]["pending_connect"] = False
                    await self._check_quarantined_handle(handle, adapter_id, address)
                    raise Fault("stale_handle", 409)
                if handle in self.connections:
                    raise Fault("stale_handle", 409)
                await self._check_quarantined_handle(handle, adapter_id, address)
                raise Fault("stale_handle", 409)
            if not result.get("services_resolved"):
                raise TimeoutError
            if pair:
                if "bond_created" in result:
                    created_bond = result["bond_created"] is True
                else:
                    created_bond = (
                        conn["known_paired_before"] is False
                        and result.get("paired") is True
                    )
                if created_bond:
                    self.store.add_ble_bond(adapter_id, address)
            conn["connected"] = True
            conn["mtu"] = int(result.get("mtu", 23))
            conn["paired"] = bool(result.get("paired", False))
            conn["services_resolved"] = True
            self._schedule_unclaimed_expiry(handle)
            resp = {
                "connection_handle": handle,
                "session_generation": gen,
                "epoch": self.epoch,
                "adapter_id": adapter_id,
                "mtu": conn["mtu"],
                "paired": conn["paired"],
                "services_resolved": True,
            }
            self._finish_idempotent(rid, fp, response=resp)
            self._emit_control(
                "ble.connection",
                {
                    "connection_handle": handle,
                    "session_generation": gen,
                    "adapter_id": adapter_id,
                    "connected": True,
                    "mtu": conn["mtu"],
                    "services_changed": False,
                },
                adapter_id,
            )
            return resp
        except asyncio.CancelledError:
            if handle is not None:
                cur_c = self.connections.get(handle)
                uncertain = bool(
                    cur_c and cur_c.get("connect_started") and not connect_returned
                )
                await self._close_handle(handle, uncertain_connect=uncertain)
            err_code = (
                "cancelled" if rid in self.cancelled_requests else "outcome_unknown"
            )
            self._finish_idempotent(rid, fp, error=err_code, status=409)
            raise
        except Fault as err:
            if handle is not None:
                cur_c = self.connections.get(handle)
                if cur_c is not None and err.code not in ("outcome_unknown", "timeout"):
                    cur_c["connect_in_flight"] = False
                if err.code in ("busy", "not_approved", "dual_mode_unsupported"):
                    # Do not disconnect an external or rejected device.
                    if cur_c is not None:
                        cur_c["connect_started"] = False
                        cur_c["connect_in_flight"] = False
                if handle in self.connections:
                    await self._close_handle(handle)
                else:
                    if closing_task := self.closing.get(handle):
                        await asyncio.shield(closing_task)
                    if handle in self.quarantined or (
                        conn is not None
                        and conn.get("connect_started")
                        and err.code
                        not in ("busy", "not_approved", "dual_mode_unsupported")
                    ):
                        await self._check_quarantined_handle(
                            handle, adapter_id, address
                        )
            self._finish_idempotent(rid, fp, error=err.code, status=err.status)
            raise
        except TimeoutError:
            if handle is not None:
                cur_c = self.connections.get(handle)
                uncertain = bool(
                    cur_c and cur_c.get("connect_started") and not connect_returned
                )
                await self._close_handle(handle, uncertain_connect=uncertain)
            self._finish_idempotent(rid, fp, error="timeout", status=409)
            raise Fault("timeout", 409) from None
        except Exception:
            if handle is not None:
                await self._close_handle(handle)
            self._finish_idempotent(rid, fp, error="gatt_failed", status=409)
            raise Fault("gatt_failed", 409) from None
        finally:
            if self.connect_tasks.get(rid) is cur_task:
                self.connect_tasks.pop(rid, None)
            if rid in self.inflight:
                self._finish_idempotent(rid, fp, error="outcome_unknown", status=409)

    async def _check_quarantined_handle(
        self, handle: str, adapter_id: str, address: str
    ) -> bool:
        q = self.quarantined.get(handle)
        connected_state: bool | None = None
        with suppress(Exception):
            connected_state = await asyncio.wait_for(
                self.backend.is_connected(adapter_id, address), timeout=5.0
            )
        if connected_state is True:
            entry = q or {
                "adapter_id": adapter_id,
                "address": address,
                "pending_connect": False,
                "since": self.clock(),
                "observed_connected": True,
            }
            entry["observed_connected"] = True
            self.quarantined[handle] = entry
            self.slots.setdefault(adapter_id, set()).add(handle)
            return False
        if connected_state is False:
            if (
                q is not None
                and q.get("pending_connect")
                and not q.get("observed_connected")
                and self.clock() - float(q.get("since", 0.0)) < self.connect_settle_s
            ):
                # Do not release an uncertain Connect slot on a single early False.
                self.slots.setdefault(adapter_id, set()).add(handle)
                return False
            self.quarantined.pop(handle, None)
            self._release_slot(adapter_id, handle)
            return True
        self.quarantined[handle] = q or {
            "adapter_id": adapter_id,
            "address": address,
            "pending_connect": False,
            "since": self.clock(),
            "observed_connected": False,
        }
        self.slots.setdefault(adapter_id, set()).add(handle)
        return False

    async def _close_handle(
        self, handle: str, *, uncertain_connect: bool = False
    ) -> bool:
        self._cancel_unclaimed_timer(handle)
        existing = self.closing.get(handle)
        if existing is not None:
            return await asyncio.shield(existing)
        c = self.connections.pop(handle, None)
        if not c:
            return False
        self._archive_handle_mutations(c)
        adapter_id = c["adapter_id"]
        address = c["address"]
        was_started = bool(c["connected"] or c.get("connect_started"))
        in_flight = bool(
            uncertain_connect
            or (c.get("connect_started") and c.get("connect_in_flight"))
        )

        async def _run_close() -> bool:
            try:
                disconnected = not was_started
                for char_handle in list(c["notifying"]):
                    with suppress(Exception):
                        await asyncio.shield(
                            asyncio.wait_for(
                                self.backend.stop_notify(
                                    adapter_id, address, char_handle
                                ),
                                timeout=2.0,
                            )
                        )
                c["notifying"].clear()
                if was_started:
                    with suppress(Exception):
                        disconnected = bool(
                            await asyncio.shield(
                                asyncio.wait_for(
                                    self.backend.disconnect(adapter_id, address),
                                    timeout=5.0,
                                )
                            )
                        )
                if disconnected and not in_flight:
                    self.quarantined.pop(handle, None)
                    self._release_slot(adapter_id, handle)
                else:
                    # Keep the slot isolated until disconnect is confirmed,
                    # settle window expires, or adapter/BlueZ restarts.
                    self.quarantined[handle] = {
                        "adapter_id": adapter_id,
                        "address": address,
                        "pending_connect": in_flight,
                        "since": self.clock(),
                        "observed_connected": False,
                    }
                    self.slots.setdefault(adapter_id, set()).add(handle)
                if was_started:
                    self._emit_control(
                        "ble.connection",
                        {
                            "connection_handle": handle,
                            "session_generation": c["generation"],
                            "adapter_id": adapter_id,
                            "connected": False,
                            "mtu": c["mtu"],
                            "services_changed": False,
                        },
                        adapter_id,
                    )
                return False if in_flight else disconnected
            finally:
                self.closing.pop(handle, None)
                self.closing_adapters.pop(handle, None)

        task = asyncio.create_task(_run_close())
        self.closing[handle] = task
        self.closing_adapters[handle] = adapter_id
        return await asyncio.shield(task)

    async def disconnect(self, handle: str, generation: int) -> dict:
        self._get_handle(handle, generation, require_approved=False)
        disconnected = await self._close_handle(handle)
        return {"connection_handle": handle, "disconnected": disconnected}

    async def services(
        self, handle: str, generation: int, refresh: bool = False
    ) -> dict:
        c = self._get_handle(handle, generation)
        self._claim_handle(handle)
        tree = await self.backend.services(c["adapter_id"], c["address"], refresh)
        c["services_changed"] = False
        return {"connection_handle": handle, "services": tree}

    async def read(self, handle: str, body: dict) -> dict:
        rid = _check_uuid(body.get("request_id"))
        gen = _positive_int(body.get("generation"))
        c = self._get_handle(handle, gen)
        self._claim_handle(handle)
        ch = body.get("characteristic_handle")
        dh = body.get("descriptor_handle")
        require((ch is not None) ^ (dh is not None))
        if ch is not None:
            ch = _positive_int(ch)
        if dh is not None:
            dh = _positive_int(dh)
        fp = {"op": "read", "handle": handle, "gen": gen, "ch": ch, "dh": dh}
        done, state_or_fut = self._begin_idempotent(rid, fp)
        if done:
            assert isinstance(state_or_fut, dict)
            return state_or_fut
        if isinstance(state_or_fut, asyncio.Future):
            return await asyncio.shield(state_or_fut)
        try:
            if c.get("services_changed"):
                self._finish_idempotent(rid, fp, error="gatt_failed", status=409)
                raise Fault("gatt_failed", 409)
            data = await self.backend.read(
                c["adapter_id"],
                c["address"],
                characteristic_handle=ch,
                descriptor_handle=dh,
            )
            resp = {"value": data.hex()}
            self._finish_idempotent(rid, fp, response=resp)
            return resp
        except asyncio.CancelledError:
            self._finish_idempotent(rid, fp, error="outcome_unknown", status=409)
            raise
        except TimeoutError:
            self._finish_idempotent(rid, fp, error="timeout", status=409)
            raise Fault("timeout", 409) from None
        except Fault as err:
            self._finish_idempotent(rid, fp, error=err.code, status=err.status)
            raise
        except Exception:
            self._finish_idempotent(rid, fp, error="gatt_failed", status=409)
            raise Fault("gatt_failed", 409) from None
        finally:
            if rid in self.inflight:
                self._finish_idempotent(rid, fp, error="outcome_unknown", status=409)

    async def write(self, handle: str, body: dict) -> dict:
        rid = _check_uuid(body.get("request_id"))
        gen = _positive_int(body.get("generation"))
        c = self._get_handle(handle, gen)
        self._claim_handle(handle)
        ch = body.get("characteristic_handle")
        dh = body.get("descriptor_handle")
        require((ch is not None) ^ (dh is not None))
        if ch is not None:
            ch = _positive_int(ch)
        if dh is not None:
            dh = _positive_int(dh)
        payload = _parse_hex(body.get("value"))
        response = body.get("response", True)
        require(type(response) is bool)
        if len(payload) > MAX_WRITE_BYTES:
            raise Fault("payload_too_large", 422)
        if ch is not None and not response:
            max_no_resp = max(20, int(c["mtu"]) - 3)
            if len(payload) > max_no_resp:
                raise Fault("payload_too_large", 422)
        fp = {
            "op": "write",
            "handle": handle,
            "gen": gen,
            "ch": ch,
            "dh": dh,
            "sha256": hashlib.sha256(payload).hexdigest(),
            "response": response,
        }
        # Never execute duplicate concurrent or replayed writes for the same request_id.
        mstore = c["mutating_requests"]
        done, state_or_fut = self._begin_idempotent(rid, fp, mutating_store=mstore)
        if done:
            assert isinstance(state_or_fut, dict)
            return state_or_fut
        if isinstance(state_or_fut, asyncio.Future):
            return await asyncio.shield(state_or_fut)
        try:
            self._get_handle(handle, gen)
            if c.get("services_changed"):
                self._finish_idempotent(
                    rid, fp, error="gatt_failed", status=409, mutating_store=mstore
                )
                raise Fault("gatt_failed", 409)
            await self.backend.write(
                c["adapter_id"],
                c["address"],
                payload,
                response,
                characteristic_handle=ch,
                descriptor_handle=dh,
            )
            resp = {"written": True}
            self._finish_idempotent(rid, fp, response=resp, mutating_store=mstore)
            return resp
        except asyncio.CancelledError:
            self._finish_idempotent(
                rid, fp, error="outcome_unknown", status=409, mutating_store=mstore
            )
            raise
        except TimeoutError:
            # Uncertain outcome: record and never auto-retry.
            self._finish_idempotent(
                rid, fp, error="outcome_unknown", status=409, mutating_store=mstore
            )
            raise Fault("outcome_unknown", 409) from None
        except Fault as err:
            self._finish_idempotent(
                rid, fp, error=err.code, status=err.status, mutating_store=mstore
            )
            raise
        except Exception:
            self._finish_idempotent(
                rid, fp, error="outcome_unknown", status=409, mutating_store=mstore
            )
            raise Fault("outcome_unknown", 409) from None
        finally:
            if rid in self.inflight:
                self._finish_idempotent(
                    rid, fp, error="outcome_unknown", status=409, mutating_store=mstore
                )

    async def notify(self, handle: str, body: dict) -> dict:
        rid = _check_uuid(body.get("request_id"))
        gen = _positive_int(body.get("generation"))
        c = self._get_handle(handle, gen)
        self._claim_handle(handle)
        ch = _positive_int(body.get("characteristic_handle"))
        enabled = body.get("enabled")
        require(type(enabled) is bool)
        fp = {"op": "notify", "handle": handle, "gen": gen, "ch": ch, "en": enabled}
        mstore = c["mutating_requests"]
        done, state_or_fut = self._begin_idempotent(rid, fp, mutating_store=mstore)
        if done:
            assert isinstance(state_or_fut, dict)
            return state_or_fut
        if isinstance(state_or_fut, asyncio.Future):
            return await asyncio.shield(state_or_fut)
        try:
            self._get_handle(handle, gen)
            if c.get("services_changed"):
                self._finish_idempotent(
                    rid, fp, error="gatt_failed", status=409, mutating_store=mstore
                )
                raise Fault("gatt_failed", 409)
            adapter_id = c["adapter_id"]
            if enabled:

                def _cb(char_uuid: str, data: bytes) -> None:
                    cur = self.connections.get(handle)
                    if not cur or cur["generation"] != gen or self.generation != gen:
                        return
                    self._emit_control(
                        "ble.notification",
                        {
                            "connection_handle": handle,
                            "session_generation": gen,
                            "characteristic_handle": ch,
                            "uuid": char_uuid,
                            "value": data.hex(),
                        },
                        adapter_id,
                    )

                await self.backend.start_notify(adapter_id, c["address"], ch, _cb)
                c["notifying"].add(ch)
            else:
                await self.backend.stop_notify(adapter_id, c["address"], ch)
                c["notifying"].discard(ch)
            resp = {"notifying": enabled}
            self._finish_idempotent(rid, fp, response=resp, mutating_store=mstore)
            return resp
        except asyncio.CancelledError:
            self._finish_idempotent(
                rid, fp, error="outcome_unknown", status=409, mutating_store=mstore
            )
            raise
        except TimeoutError:
            self._finish_idempotent(
                rid, fp, error="outcome_unknown", status=409, mutating_store=mstore
            )
            raise Fault("outcome_unknown", 409) from None
        except Fault as err:
            self._finish_idempotent(
                rid, fp, error=err.code, status=err.status, mutating_store=mstore
            )
            raise
        except Exception:
            self._finish_idempotent(
                rid, fp, error="gatt_failed", status=409, mutating_store=mstore
            )
            raise Fault("gatt_failed", 409) from None
        finally:
            if rid in self.inflight:
                self._finish_idempotent(
                    rid, fp, error="outcome_unknown", status=409, mutating_store=mstore
                )

    async def pair(self, handle: str, body: dict) -> dict:
        rid = _check_uuid(body.get("request_id"))
        gen = _positive_int(body.get("generation"))
        c = self._get_handle(handle, gen)
        self._claim_handle(handle)
        action = body.get("action")
        require(action in ("pair", "unpair"))
        fp = {"op": "pair", "handle": handle, "gen": gen, "action": action}
        mstore = c["mutating_requests"]
        done, state_or_fut = self._begin_idempotent(rid, fp, mutating_store=mstore)
        if done:
            assert isinstance(state_or_fut, dict)
            return state_or_fut
        if isinstance(state_or_fut, asyncio.Future):
            return await asyncio.shield(state_or_fut)
        try:
            adapter_id = c["adapter_id"]
            address = c["address"]

            def _valid() -> bool:
                cur = self.connections.get(handle)
                cfg_now = self._adapter_cfg(adapter_id)
                return bool(
                    cur
                    and not cur.get("revoked")
                    and not cur.get("cancelled")
                    and cur["generation"] == gen
                    and self.generation == gen
                    and self.enabled
                    and self._session_active()
                    and not self.awaiting_resync
                    and not self.closed
                    and not self.is_maintenance()
                    and not self.grace_expired
                    and cfg_now["role"] in ("ble_only", "dual")
                    and cfg_now["connect_enabled"]
                    and self._allowed(adapter_id, address, c["address_type"])
                )

            if action == "unpair":
                if self.is_route_device(
                    adapter_id, address
                ) or not self.store.has_ble_bond(adapter_id, address):
                    self._finish_idempotent(
                        rid,
                        fp,
                        error="bond_not_owned",
                        status=409,
                        mutating_store=mstore,
                    )
                    raise Fault("bond_not_owned", 409)
                if await self.backend.is_dual_mode(adapter_id, address):
                    self._finish_idempotent(
                        rid,
                        fp,
                        error="dual_mode_unsupported",
                        status=409,
                        mutating_store=mstore,
                    )
                    raise Fault("dual_mode_unsupported", 409)
                paired_now = await self.backend.is_paired(adapter_id, address)
                if paired_now is False:
                    self.store.remove_ble_bond(adapter_id, address)
                    c["paired"] = False
                    resp = {"paired": False}
                    self._finish_idempotent(
                        rid, fp, response=resp, mutating_store=mstore
                    )
                    return resp
                if paired_now is not True:
                    self._finish_idempotent(
                        rid,
                        fp,
                        error="bond_not_owned",
                        status=409,
                        mutating_store=mstore,
                    )
                    raise Fault("bond_not_owned", 409)
                self._get_handle(handle, gen)
                if self.is_route_device(
                    adapter_id, address
                ) or not self.store.has_ble_bond(adapter_id, address):
                    self._finish_idempotent(
                        rid,
                        fp,
                        error="bond_not_owned",
                        status=409,
                        mutating_store=mstore,
                    )
                    raise Fault("bond_not_owned", 409)

                def _unpair_valid() -> bool:
                    return bool(
                        _valid()
                        and not self.is_route_device(adapter_id, address)
                        and self.store.has_ble_bond(adapter_id, address)
                    )

                await self.backend.unpair(adapter_id, address, _unpair_valid)
                self.store.remove_ble_bond(adapter_id, address)
                c["paired"] = False
                resp = {"paired": False}
                self._finish_idempotent(rid, fp, response=resp, mutating_store=mstore)
                return resp

            already = await self.backend.is_paired(adapter_id, address)
            if already is False and self.store.has_ble_bond(adapter_id, address):
                self.store.remove_ble_bond(adapter_id, address)
            if already is not True:
                if not _valid():
                    raise Fault("stale_handle", 409)
                created = await self.backend.pair(adapter_id, address, _valid)
                if created is True:
                    self.store.add_ble_bond(adapter_id, address)
            c["paired"] = True
            resp = {"paired": True}
            self._finish_idempotent(rid, fp, response=resp, mutating_store=mstore)
            return resp
        except asyncio.CancelledError:
            self._finish_idempotent(
                rid, fp, error="outcome_unknown", status=409, mutating_store=mstore
            )
            raise
        except TimeoutError:
            self._finish_idempotent(
                rid, fp, error="outcome_unknown", status=409, mutating_store=mstore
            )
            raise Fault("outcome_unknown", 409) from None
        except Fault as err:
            self._finish_idempotent(
                rid, fp, error=err.code, status=err.status, mutating_store=mstore
            )
            raise
        except Exception:
            self._finish_idempotent(
                rid, fp, error="outcome_unknown", status=409, mutating_store=mstore
            )
            raise Fault("outcome_unknown", 409) from None
        finally:
            if rid in self.inflight:
                self._finish_idempotent(
                    rid, fp, error="outcome_unknown", status=409, mutating_store=mstore
                )

    async def clear_cache(self, handle: str, body: dict) -> dict:
        rid = _check_uuid(body.get("request_id"))
        gen = _positive_int(body.get("generation"))
        c = self._get_handle(handle, gen)
        self._claim_handle(handle)
        fp = {"op": "clear_cache", "handle": handle, "gen": gen}
        done, state_or_fut = self._begin_idempotent(rid, fp)
        if done:
            assert isinstance(state_or_fut, dict)
            return state_or_fut
        if isinstance(state_or_fut, asyncio.Future):
            return await asyncio.shield(state_or_fut)
        try:
            await self.backend.clear_cache(c["adapter_id"], c["address"])
            c["services_changed"] = False
            resp = {"cleared": True}
            self._finish_idempotent(rid, fp, response=resp)
            return resp
        except asyncio.CancelledError:
            self._finish_idempotent(rid, fp, error="outcome_unknown", status=409)
            raise
        except TimeoutError:
            self._finish_idempotent(rid, fp, error="timeout", status=409)
            raise Fault("timeout", 409) from None
        except Fault as err:
            self._finish_idempotent(rid, fp, error=err.code, status=err.status)
            raise
        except Exception:
            self._finish_idempotent(rid, fp, error="gatt_failed", status=409)
            raise Fault("gatt_failed", 409) from None
        finally:
            if rid in self.inflight:
                self._finish_idempotent(rid, fp, error="outcome_unknown", status=409)
