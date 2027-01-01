"""Dedicated BlueZ D-Bus client for BLE proxy scanning and GATT operations.

Uses its own MessageBus connection so BlueZ merges LE discovery filters
independently from Classic BR/EDR discovery in ``bluadio.bluez.BlueZ``.
Never opens a bus or starts discovery while BLE proxy is disabled.
"""

import asyncio
import hashlib
import re
import time
from collections.abc import Callable
from contextlib import suppress
from typing import Any

from dbus_fast import BusType, Message, MessageType, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.constants import PropertyAccess
from dbus_fast.service import ServiceInterface, dbus_property, method

from .bluez import ADAPTER, BLUEZ, DBUS, DEVICE, SINK, props, transport
from .ledger import Fault, require

GATT_SERVICE = BLUEZ + ".GattService1"
GATT_CHAR = BLUEZ + ".GattCharacteristic1"
GATT_DESC = BLUEZ + ".GattDescriptor1"
BLE_AGENT = "/org/bluadio/ble_agent"
AGENT_MANAGER = BLUEZ + ".AgentManager1"
DEFAULT_MTU = 23
MONITOR_MANAGER = BLUEZ + ".AdvertisementMonitorManager1"


class PassiveMonitor(ServiceInterface):
    """Subscribe to LE advertisements without issuing active scan requests."""

    def __init__(self):
        super().__init__(BLUEZ + ".AdvertisementMonitor1")
        self.released = False

    @dbus_property(access=PropertyAccess.READ)
    def Type(self) -> "s":  # type: ignore[name-defined]  # noqa: F821
        return "or_patterns"

    @dbus_property(access=PropertyAccess.READ)
    def Patterns(self) -> "a(yyay)":  # type: ignore[valid-type]  # noqa: F821
        # Match HA passive flags. BlueZ rejects monitors with over 16 patterns.
        return [[0, 1, bytes([flag])] for flag in (0x02, 0x04, 0x05, 0x06, 0x18, 0x1A)]

    @method()
    def Release(self):
        self.released = True

    @method()
    def Activate(self):
        self.released = False

    @method()
    def DeviceFound(self, device: "o"):  # type: ignore[name-defined]  # noqa: F821
        pass  # Device1 signals deliver the advertisement payload.

    @method()
    def DeviceLost(self, device: "o"):  # type: ignore[name-defined]  # noqa: F821
        pass


def _unpack(value: Any) -> Any:
    if isinstance(value, Variant):
        return _unpack(value.value)
    if isinstance(value, dict):
        return {str(k): _unpack(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_unpack(v) for v in value]
    return value


def _to_hex(value: Any) -> str:
    unpacked = _unpack(value)
    if isinstance(unpacked, (bytes, bytearray, memoryview)):
        return bytes(unpacked).hex()
    if isinstance(unpacked, list):
        return bytes(int(x) & 0xFF for x in unpacked).hex()
    return ""


def _path_handle(path: str, fallback: int) -> int:
    match = re.search(r"(?:service|char|desc)([0-9a-fA-F]{4})$", path)
    if match:
        return int(match.group(1), 16)
    return fallback


def _adapter_id(address: str) -> str:
    return "bt-" + hashlib.sha256(address.upper().encode()).hexdigest()[:24]


def _is_classic_uuid(uuid: str) -> bool:
    u = uuid.lower()
    if len(u) != 36 or not u.endswith("-0000-1000-8000-00805f9b34fb"):
        return False
    try:
        short = int(u[:8], 16)
    except ValueError:
        return False
    return (0x0001 <= short <= 0x0100) or (0x1100 <= short <= 0x14FF)


def _extract_ad(d: dict, observed_at: float) -> dict | None:
    address = d.get("Address")
    if not isinstance(address, str) or not address:
        return None
    addr_type = d.get("AddressType")
    rssi = d.get("RSSI")
    tx_power = d.get("TxPower")
    raw_service_data = d.get("ServiceData") or {}
    service_data: dict[str, str] = {}
    if isinstance(raw_service_data, dict):
        for uuid, payload in raw_service_data.items():
            hx = _to_hex(payload)
            if isinstance(uuid, str):
                service_data[uuid.lower()] = hx
    raw_mfr = d.get("ManufacturerData") or {}
    mfr_data: dict[str, str] = {}
    if isinstance(raw_mfr, dict):
        for company_id, payload in raw_mfr.items():
            try:
                cid = str(int(company_id))
            except (TypeError, ValueError):
                continue
            mfr_data[cid] = _to_hex(payload)
    uuids = [str(u).lower() for u in (d.get("UUIDs") or []) if isinstance(u, str)]
    name = d.get("Name")
    if not isinstance(name, str) or not name:
        alias = d.get("Alias")
        # BlueZ fills Alias with the hyphenated address when no name exists.
        if (
            isinstance(alias, str)
            and alias
            and alias.replace("-", ":").upper() != address.upper()
        ):
            name = alias
        else:
            name = None
    has_classic_marker = bool(d.get("Class")) or any(_is_classic_uuid(u) for u in uuids)
    has_le_payload = bool(
        service_data
        or mfr_data
        or d.get("AdvertisingFlags")
        or d.get("AdvertisingData")
    )
    has_le_uuid = any(not _is_classic_uuid(u) for u in uuids)
    is_random = addr_type == "random"
    has_le_name_or_rssi = bool(name or type(rssi) is int or type(tx_power) is int)
    # Never classify a device as BLE solely from a public address type.
    if not (
        has_le_payload
        or has_le_uuid
        or is_random
        or (not has_classic_marker and addr_type == "public" and has_le_name_or_rssi)
    ):
        return None
    return {
        "observed_at": observed_at,
        "address": address.upper(),
        "address_type": addr_type if addr_type in ("public", "random") else "public",
        "rssi": int(rssi) if type(rssi) is int else -127,
        "name": name,
        "tx_power": int(tx_power) if type(tx_power) is int else None,
        "service_uuids": uuids,
        "service_data": service_data,
        "manufacturer_data": mfr_data,
        "raw": None,  # BlueZ D-Bus does not expose raw HCI advertising bytes.
    }


def _is_dual_mode(d: dict) -> bool:
    if d.get("Class"):
        return True
    uuids = [str(u).lower() for u in (d.get("UUIDs") or [])]
    if SINK in uuids:
        return True
    return any(_is_classic_uuid(u) for u in uuids)


class BleBlueZ:
    """Separate D-Bus connection owning only BLE discovery, GATT, and pairing."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        *,
        connect_settle_s: float = 35.0,
    ) -> None:
        self.clock = clock
        self.connect_settle_s = max(0.01, float(connect_settle_s))
        self.bus: MessageBus | None = None
        self.lock = asyncio.Lock()
        self.owner = ""
        self.agent = False
        self.paths: dict[str, str] = {}
        self.adapters_by_path: dict[str, str] = {}
        self.devices: dict[str, dict] = {}
        self.observers: dict[str, Callable[[dict], None]] = {}
        self.passive_failed: set[str] = set()
        self.monitors: dict[str, tuple[str, PassiveMonitor]] = {}
        self.scanning: set[str] = set()
        self.scan_uncertain: set[str] = set()
        self.busy_recovery: set[str] = set()
        self.allowed_agent: dict[str, Callable[[], bool]] = {}
        self.disconnect_cbs: dict[tuple[str, str], Callable[[], None]] = {}
        self.services_changed_cbs: dict[tuple[str, str], Callable[[], None]] = {}
        self.notify_cbs: dict[tuple[str, int], Callable[[str, bytes], None]] = {}
        self.notify_cbs_by_path: dict[
            str, tuple[int, Callable[[str, bytes], None]]
        ] = {}
        self.notify_paths: dict[tuple[str, str, int], str] = {}
        self.owned_connections: set[tuple[str, str]] = set()
        self.pending_connects: dict[tuple[str, str], float] = {}
        self.late_connected: set[tuple[str, str]] = set()
        self.gatt_cache: dict[tuple[str, str], dict] = {}
        self.gatt_objects: dict[str, dict[str, dict]] = {}
        self.on_bond_lost: Callable[[str, str], None] | None = None
        self._session_id: int = 1
        self._bluez_gen: int = 1
        self._reconcile_after_reconnect: bool = False
        self._connecting: set[tuple[str, str]] = set()

    def scan_session(self) -> int:
        return self._session_id

    def bluez_generation(self) -> int:
        return self._bluez_gen

    def _reset_connections_on_bluez_restart(self) -> None:
        self._bluez_gen += 1
        self.pending_connects.clear()
        self.late_connected.clear()
        self.owned_connections.clear()
        self.gatt_cache.clear()
        self.notify_cbs.clear()
        self.notify_cbs_by_path.clear()
        self.notify_paths.clear()
        self.services_changed_cbs.clear()
        cbs = list(self.disconnect_cbs.values())
        self.disconnect_cbs.clear()
        for cb in cbs:
            cb()

    async def open(self) -> None:
        async with self.lock:
            prev_owner = self.owner
            bus_reconnected = False
            if not self.bus or not self.bus.connected:
                bus_reconnected = self.bus is not None
                self.bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
                self.bus.add_message_handler(self.handle)
                self.owner = ""
                self.agent = False
                for monitor_id in list(self.monitors):
                    self._drop_monitor(monitor_id)
                self.passive_failed.clear()
                self.scanning.clear()
                self.scan_uncertain.clear()
                self.busy_recovery.clear()
                self.observers.clear()
                await self.call(
                    "/org/freedesktop/DBus",
                    DBUS,
                    "AddMatch",
                    "s",
                    ["type='signal',sender='org.bluez'"],
                    DBUS,
                )
                await self.call(
                    "/org/freedesktop/DBus",
                    DBUS,
                    "AddMatch",
                    "s",
                    [
                        "type='signal',sender='org.freedesktop.DBus',"
                        "interface='org.freedesktop.DBus',"
                        "member='NameOwnerChanged',arg0='org.bluez'"
                    ],
                    DBUS,
                )
            owner = (
                await self.call(
                    "/org/freedesktop/DBus", DBUS, "GetNameOwner", "s", [BLUEZ], DBUS
                )
            )[0]
            owner_changed = bool(prev_owner and owner != prev_owner)
            if owner != self.owner:
                self.agent = False
                self.allowed_agent.clear()
                for monitor_id in list(self.monitors):
                    self._drop_monitor(monitor_id)
                self.passive_failed.clear()
                self.scanning.clear()
                self.scan_uncertain.clear()
                self.busy_recovery.clear()
                self.observers.clear()
                self.owner = owner
            if bus_reconnected or owner_changed:
                self._session_id += 1
            if owner_changed:
                self._reconcile_after_reconnect = False
                self._reset_connections_on_bluez_restart()
            elif bus_reconnected:
                self._reconcile_after_reconnect = True

    async def call(
        self,
        path: str,
        interface: str,
        member: str,
        sig: str = "",
        body: list | None = None,
        dest: str = BLUEZ,
        limit: float = 10.0,
    ) -> list:
        if not self.bus or not self.bus.connected:
            raise Fault("adapter_unavailable", 409)
        msg = Message(
            destination=self.owner if dest == BLUEZ and self.owner else dest,
            path=path,
            interface=interface,
            member=member,
            signature=sig,
            body=body or [],
        )
        async with asyncio.timeout(limit):
            reply = await self.bus.call(msg)
        if not reply:
            raise TimeoutError
        if reply.message_type != MessageType.METHOD_RETURN:
            err_name = str(reply.error_name or "")
            if member == "StartDiscovery" and err_name == "org.bluez.Error.InProgress":
                raise Fault("discovery_busy", 409)
            if member == "Connect" and err_name == "org.bluez.Error.AlreadyConnected":
                raise Fault("busy", 409)
            if (
                member == "StartNotify"
                and err_name == "org.bluez.Error.AlreadyConnected"
            ):
                return []
            if member == "StopNotify" and err_name in (
                "org.bluez.Error.Failed",
                "org.bluez.Error.DoesNotExist",
            ):
                return []
            if member == "StopDiscovery" and (
                err_name == "org.bluez.Error.DoesNotExist"
                or (
                    err_name == "org.bluez.Error.Failed"
                    and "no discovery started" in str(reply.body).lower()
                )
            ):
                raise Fault("not_discovering", 409)
            if err_name in (
                "org.freedesktop.DBus.Error.NoReply",
                "org.bluez.Error.InProgress",
            ):
                raise TimeoutError
            if member == "Pair":
                raise Fault("pairing_rejected", 409)
            raise Fault("gatt_failed", 409)
        return reply.body

    async def objects(self, limit: float | None = None) -> dict:
        await self.open()
        raw = (
            await self.call(
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "GetManagedObjects",
                limit=limit if limit is not None else 10.0,
            )
        )[0]
        self.gatt_objects = {
            p: {iface: props(vals) for iface, vals in ifaces.items()}
            for p, ifaces in raw.items()
        }
        return self.gatt_objects

    def supported_scan_modes(self, adapter_id: str) -> list[str]:
        if adapter_id in self.passive_failed:
            return ["active"]
        manager = self.gatt_objects.get(self.paths.get(adapter_id, ""), {}).get(
            MONITOR_MANAGER, {}
        )
        return (
            ["active", "passive"]
            if "or_patterns" in manager.get("SupportedMonitorTypes", [])
            else ["active"]
        )

    def _drop_monitor(self, aid: str) -> None:
        path, monitor = self.monitors.pop(aid)
        if self.bus and self.bus.connected:
            self.bus.unexport(path, monitor)

    async def adapters(self) -> list[dict]:
        objects = await self.objects()
        self.devices = {
            p: dict(ifaces[DEVICE]) for p, ifaces in objects.items() if DEVICE in ifaces
        }
        self.paths = {}
        self.adapters_by_path = {}
        result = []
        for path, ifaces in objects.items():
            if ADAPTER not in ifaces:
                continue
            d = ifaces[ADAPTER]
            address = d.get("Address")
            if not isinstance(address, str) or not address:
                continue
            aid = _adapter_id(address)
            if aid in self.monitors and self.monitors[aid][1].released:
                self.passive_failed.add(aid)
            self.paths[aid] = path
            self.adapters_by_path[path] = aid
            roles = d.get("Roles")
            uuids = [str(u).lower() for u in (d.get("UUIDs") or [])]
            le_supported = (
                "central" in roles
                if isinstance(roles, list)
                else any(u.startswith("000018") for u in uuids)
                or bool(d.get("Powered"))
            )
            result.append(
                {
                    "adapter_id": aid,
                    "name": d.get("Name", "Bluetooth"),
                    "transport": transport(path),
                    "available": bool(d.get("Powered")),
                    "le_supported": bool(le_supported),
                    "supported_scan_modes": self.supported_scan_modes(aid),
                    "error_code": None if d.get("Powered") else "powered_off",
                }
            )
        if self._reconcile_after_reconnect:
            self._reconcile_after_reconnect = False
            live_connected: set[tuple[str, str]] = set()
            for d in self.devices.values():
                if d.get("Connected"):
                    dev_aid = self.adapters_by_path.get(d.get("Adapter", ""))
                    dev_addr = str(d.get("Address", "")).upper()
                    if dev_aid and dev_addr:
                        live_connected.add((dev_aid, dev_addr))
            for key in list(self.disconnect_cbs):
                if key not in live_connected and key not in self._connecting:
                    self.owned_connections.discard(key)
                    self.gatt_cache.pop(key, None)
                    self.services_changed_cbs.pop(key, None)
                    if cb := self.disconnect_cbs.pop(key, None):
                        cb()
        return result

    def handle(self, message: Message) -> Message | None:
        if (
            message.message_type == MessageType.SIGNAL
            and message.sender == "org.freedesktop.DBus"
            and message.interface == DBUS
            and message.member == "NameOwnerChanged"
            and len(message.body) == 3
            and message.body[0] == BLUEZ
        ):
            _, old_owner, new_owner = message.body
            if old_owner and old_owner == self.owner and new_owner != old_owner:
                self.agent = False
                self.allowed_agent.clear()
                for monitor_id in list(self.monitors):
                    self._drop_monitor(monitor_id)
                self.passive_failed.clear()
                self.scanning.clear()
                self.scan_uncertain.clear()
                self.busy_recovery.clear()
                self.observers.clear()
                self.owner = str(new_owner or "")
                self._session_id += 1
                self._reconcile_after_reconnect = False
                self._reset_connections_on_bluez_restart()
            return None
        if not self.owner or message.sender != self.owner:
            return None
        if (
            message.message_type == MessageType.METHOD_CALL
            and message.path == BLE_AGENT
            and message.interface == BLUEZ + ".Agent1"
        ):
            if message.member in ("Cancel", "Release"):
                if message.member == "Release":
                    self.agent = False
                return Message.new_method_return(message)
            if message.body:
                dev_path = message.body[0]
                valid = self.allowed_agent.get(dev_path)
                if (
                    valid
                    and valid()
                    and message.member
                    in ("RequestAuthorization", "RequestConfirmation")
                ):
                    return Message.new_method_return(message)
            return Message.new_error(
                message,
                "org.bluez.Error.Rejected",
                "Only explicitly approved BLE Just Works pairing is permitted.",
            )
        if message.message_type != MessageType.SIGNAL:
            return None
        if message.member == "InterfacesAdded":
            path, interfaces = message.body
            unpacked = {iface: props(vals) for iface, vals in interfaces.items()}
            self.gatt_objects[path] = unpacked
            if DEVICE in unpacked:
                self._on_device_update(path, unpacked[DEVICE], is_new=True)
            if (
                GATT_SERVICE in unpacked
                or GATT_CHAR in unpacked
                or GATT_DESC in unpacked
            ):
                self._invalidate_by_path(path)
        elif message.member == "PropertiesChanged" and message.path:
            iface, changed, _invalidated = message.body
            delta = props(changed)
            self.gatt_objects.setdefault(message.path, {}).setdefault(iface, {}).update(
                delta
            )
            if iface == DEVICE:
                self._on_device_update(message.path, delta, is_new=False)
            elif iface == GATT_CHAR and "Value" in delta:
                self._on_char_value(message.path, delta["Value"])
        elif message.member == "InterfacesRemoved":
            path, removed = message.body
            if path in self.gatt_objects:
                for iface in removed:
                    self.gatt_objects[path].pop(iface, None)
                if not self.gatt_objects[path]:
                    self.gatt_objects.pop(path, None)
            if DEVICE in removed:
                old = self.devices.pop(path, None)
                if old:
                    if old.get("Paired") is True and self.on_bond_lost:
                        aid = self.adapters_by_path.get(old.get("Adapter", ""))
                        addr = str(old.get("Address", "")).upper()
                        if aid and addr:
                            self.on_bond_lost(aid, addr)
                    self._notify_disconnect(old)
            if any(i in removed for i in (GATT_SERVICE, GATT_CHAR, GATT_DESC)):
                self._invalidate_by_path(path)
        return None

    def _clear_notify_tracking(self, adapter_id: str, address: str) -> None:
        target = address.upper()
        for key in list(self.notify_paths):
            if key[0] == adapter_id and key[1] == target:
                char_path = self.notify_paths.pop(key)
                self.notify_cbs.pop((char_path, key[2]), None)
                self.notify_cbs_by_path.pop(char_path, None)

    def _notify_disconnect(self, d: dict) -> None:
        aid = self.adapters_by_path.get(d.get("Adapter", ""))
        address = str(d.get("Address", "")).upper()
        if aid and address:
            key = (aid, address)
            self._clear_notify_tracking(aid, address)
            self.owned_connections.discard(key)
            self.pending_connects.pop(key, None)
            self.late_connected.discard(key)
            self.gatt_cache.pop(key, None)
            self.services_changed_cbs.pop(key, None)
            if cb := self.disconnect_cbs.pop(key, None):
                cb()

    def _invalidate_by_path(self, path: str) -> None:
        # GATT paths look like /org/bluez/hci0/dev_AA_BB_.../service0010/...
        dev_path = path.split("/service", 1)[0]
        d = self.devices.get(dev_path)
        if not d:
            return
        aid = self.adapters_by_path.get(d.get("Adapter", ""))
        address = str(d.get("Address", "")).upper()
        if aid and address:
            self.gatt_cache.pop((aid, address), None)
            if cb := self.services_changed_cbs.get((aid, address)):
                cb()

    def _on_char_value(self, char_path: str, raw_value: Any) -> None:
        dev_path = char_path.split("/service", 1)[0]
        d = self.devices.get(dev_path)
        if not d:
            return
        aid = self.adapters_by_path.get(d.get("Adapter", ""))
        address = str(d.get("Address", "")).upper()
        if not aid or not address:
            return
        char_props = self.gatt_objects.get(char_path, {}).get(GATT_CHAR, {})
        uuid = str(char_props.get("UUID", "")).lower()
        data = bytes.fromhex(_to_hex(raw_value))
        by_path = self.notify_cbs_by_path.get(char_path)
        if by_path is not None:
            _handle, notify_cb = by_path
            notify_cb(uuid, data)
            return
        cache = self.gatt_cache.get((aid, address)) or {}
        handle = cache.get("char_handles_by_path", {}).get(char_path)
        if handle is None:
            handle = _path_handle(char_path, -1)
        fallback_cb = self.notify_cbs.get((char_path, handle))
        if fallback_cb:
            fallback_cb(uuid, data)

    def _on_device_update(self, path: str, delta: dict, *, is_new: bool) -> None:
        prev = dict(self.devices.get(path, {}))
        was_connected = prev.get("Connected")
        was_paired = prev.get("Paired")
        was_resolved = prev.get("ServicesResolved")
        d = self.devices.setdefault(path, {})
        d.update(delta)
        aid = self.adapters_by_path.get(d.get("Adapter", ""))
        address = str(d.get("Address", "")).upper()
        if was_paired is True and delta.get("Paired") is False and aid and address:
            if self.on_bond_lost:
                self.on_bond_lost(aid, address)
        if delta.get("Connected") is True and aid and address:
            key = (aid, address)
            if key in self.pending_connects:
                self.pending_connects.pop(key, None)
                self.owned_connections.add(key)
                self.late_connected.add(key)
        if was_connected is True and delta.get("Connected") is False:
            self._notify_disconnect(d)
        if (
            not is_new
            and was_resolved is False
            and delta.get("ServicesResolved") is True
            and aid
            and address
        ):
            self.gatt_cache.pop((aid, address), None)
            if cb := self.services_changed_cbs.get((aid, address)):
                cb()
        if not aid:
            return
        observe = self.observers.get(aid)
        if not observe:
            return
        if not is_new:
            delta_has_le_payload = bool(
                {
                    "ServiceData",
                    "ManufacturerData",
                    "AdvertisingFlags",
                    "AdvertisingData",
                }
                & delta.keys()
            )
            delta_uuids = [
                str(u).lower() for u in (delta.get("UUIDs") or []) if isinstance(u, str)
            ]
            prev_uuids = {
                str(u).lower() for u in (prev.get("UUIDs") or []) if isinstance(u, str)
            }
            delta_has_new_le_uuid = any(
                not _is_classic_uuid(u) and u not in prev_uuids for u in delta_uuids
            )
            if _is_dual_mode(d):
                if not (delta_has_le_payload or delta_has_new_le_uuid):
                    return
            else:
                name_changed = (
                    "Name" in delta
                    and isinstance(delta.get("Name"), str)
                    and bool(delta["Name"])
                    and delta["Name"] != prev.get("Name")
                )
                if not (
                    delta_has_le_payload
                    or "RSSI" in delta
                    or "TxPower" in delta
                    or delta_has_new_le_uuid
                    or name_changed
                ):
                    return
        payload = _extract_ad(d, self.clock())
        if payload is not None:
            observe(payload)

    def _adapter_path(self, adapter_id: str) -> str:
        path = self.paths.get(adapter_id)
        require(path is not None, "adapter_unavailable", 409)
        assert path is not None
        return path

    async def start_scan(
        self, adapter_id: str, mode: str, observe: Callable[[dict], None]
    ) -> None:
        require(
            mode in self.supported_scan_modes(adapter_id), "unsupported_scan_mode", 422
        )
        if adapter_id in self.scan_uncertain:
            raise Fault("outcome_unknown", 409)
        if adapter_id in self.scanning:
            self.observers[adapter_id] = observe
            return
        await self.open()
        path = self._adapter_path(adapter_id)
        if mode == "passive":
            assert self.bus is not None
            root = "/org/bluadio/monitor/" + adapter_id.replace("-", "_")
            monitor = PassiveMonitor()
            self.monitors[adapter_id] = (root, monitor)
            self.observers[adapter_id] = observe
            try:
                await self.call(path, MONITOR_MANAGER, "RegisterMonitor", "o", [root])
                # BlueZ consumes InterfacesAdded after registration (as in Bleak).
                self.bus.export(root, monitor)
            except (TimeoutError, asyncio.CancelledError):
                self.observers.pop(adapter_id, None)
                self.scan_uncertain.add(adapter_id)
                raise
            except BaseException:
                self.passive_failed.add(adapter_id)
                self.observers.pop(adapter_id, None)
                if adapter_id in self.monitors:
                    self._drop_monitor(adapter_id)
                raise
            self.scanning.add(adapter_id)
            return
        await self.call(
            path,
            ADAPTER,
            "SetDiscoveryFilter",
            "a{sv}",
            [
                {
                    "Transport": Variant("s", "le"),
                    "DuplicateData": Variant("b", True),
                }
            ],
        )
        self.observers[adapter_id] = observe
        try:
            await self.call(path, ADAPTER, "StartDiscovery")
        except Fault as err:
            self.observers.pop(adapter_id, None)
            if err.code != "discovery_busy":
                raise
            # BlueZ tracks discovery by D-Bus sender even when Discovering
            # is false. Release only this BLE connection's session once.
            self.scan_uncertain.add(adapter_id)
            if adapter_id not in self.busy_recovery:
                self.busy_recovery.add(adapter_id)
                await self.stop_scan(adapter_id)
            raise Fault("outcome_unknown", 409) from err
        except (TimeoutError, asyncio.CancelledError):
            self.observers.pop(adapter_id, None)
            self.scan_uncertain.add(adapter_id)
            raise
        except BaseException:
            self.observers.pop(adapter_id, None)
            raise
        self.busy_recovery.discard(adapter_id)
        self.scan_uncertain.discard(adapter_id)
        self.scanning.add(adapter_id)

    async def stop_scan(self, adapter_id: str) -> bool:
        self.observers.pop(adapter_id, None)
        if adapter_id not in self.scanning and adapter_id not in self.scan_uncertain:
            return True
        if not self.bus or not self.bus.connected:
            self.scanning.discard(adapter_id)
            self.scan_uncertain.discard(adapter_id)
            return True
        path = self.paths.get(adapter_id)
        if not path:
            return False
        try:
            if adapter_id in self.monitors:
                obj, monitor = self.monitors[adapter_id]
                if not monitor.released:
                    await self.call(
                        path,
                        MONITOR_MANAGER,
                        "UnregisterMonitor",
                        "o",
                        [obj],
                    )
                if adapter_id in self.monitors:
                    self._drop_monitor(adapter_id)
            else:
                await self.call(path, ADAPTER, "StopDiscovery")
        except Fault as err:
            if err.code == "not_discovering":
                self.scanning.discard(adapter_id)
                self.scan_uncertain.discard(adapter_id)
                return True
            self.scanning.discard(adapter_id)
            self.scan_uncertain.add(adapter_id)
            return False
        except TimeoutError:
            self.scanning.discard(adapter_id)
            self.scan_uncertain.add(adapter_id)
            return False
        self.scanning.discard(adapter_id)
        self.scan_uncertain.discard(adapter_id)
        return True

    async def is_discovering(self, adapter_id: str) -> bool | None:
        path = self.paths.get(adapter_id)
        try:
            objects = await self.objects()
        except (Fault, TimeoutError):
            return None
        if not path or path not in objects or ADAPTER not in objects[path]:
            self.scanning.discard(adapter_id)
            self.scan_uncertain.discard(adapter_id)
            return False
        a = objects[path][ADAPTER]
        if adapter_id in self.monitors:
            if not self.monitors[adapter_id][1].released:
                return True
            self._drop_monitor(adapter_id)
            self.scanning.discard(adapter_id)
            return False
        if adapter_id in self.busy_recovery and adapter_id not in self.scanning:
            # Global Discovering may belong to another sender. Only our
            # StopDiscovery reply establishes release after InProgress.
            return None if adapter_id in self.scan_uncertain else False
        active = bool(a.get("Powered")) and bool(a.get("Discovering"))
        if not active:
            self.scanning.discard(adapter_id)
            self.scan_uncertain.discard(adapter_id)
        return active

    async def _lookup_device(
        self, adapter_id: str, address: str, *, limit: float | None = None
    ) -> tuple[str, dict] | None:
        path = self._adapter_path(adapter_id)
        objects = await self.objects(limit=limit)
        target = address.upper()
        for dev_path, ifaces in objects.items():
            if DEVICE not in ifaces:
                continue
            d = ifaces[DEVICE]
            if d.get("Adapter") == path and str(d.get("Address", "")).upper() == target:
                self.devices[dev_path] = dict(d)
                return dev_path, d
        return None

    async def _find_device(
        self, adapter_id: str, address: str, *, limit: float | None = None
    ) -> tuple[str, dict]:
        found = await self._lookup_device(adapter_id, address, limit=limit)
        if found is None:
            raise Fault("gatt_failed", 409)
        return found

    async def is_connected(self, adapter_id: str, address: str) -> bool | None:
        target = address.upper()
        key = (adapter_id, target)
        in_flight = key in self._connecting
        pending_since = self.pending_connects.get(key)
        try:
            found = await self._lookup_device(adapter_id, target)
        except (Fault, TimeoutError):
            return None
        if found is not None and found[1].get("Connected") is True:
            if pending_since is not None or in_flight:
                self.pending_connects.pop(key, None)
                self.owned_connections.add(key)
                self.late_connected.add(key)
            return True
        if in_flight:
            # Connect call is still awaiting BlueZ; never drop ownership yet.
            return None
        if pending_since is not None:
            if self.clock() - pending_since < self.connect_settle_s:
                return None
            self.pending_connects.pop(key, None)
            self.late_connected.discard(key)
            self.owned_connections.discard(key)
            return False
        if found is None:
            self.owned_connections.discard(key)
            self.late_connected.discard(key)
            return False
        connected = bool(found[1].get("Connected"))
        if not connected:
            self.owned_connections.discard(key)
            self.late_connected.discard(key)
        return connected

    async def is_dual_mode(self, adapter_id: str, address: str) -> bool:
        try:
            _, d = await self._find_device(adapter_id, address)
            return _is_dual_mode(d)
        except Fault:
            return False

    async def is_paired(self, adapter_id: str, address: str) -> bool | None:
        try:
            found = await self._lookup_device(adapter_id, address)
        except (Fault, TimeoutError):
            return None
        if found is None:
            return None
        paired = found[1].get("Paired")
        if paired is True:
            return True
        if paired is False:
            return False
        return None

    async def connect(
        self,
        adapter_id: str,
        address: str,
        address_type: str,
        timeout_s: float,
        pair: bool,
        on_disconnect: Callable[[], None],
        on_services_changed: Callable[[], None],
        valid: Callable[[], bool] | None = None,
    ) -> dict:
        target = address.upper()
        key = (adapter_id, target)
        deadline = self.clock() + max(1.0, float(timeout_s))

        def _remaining() -> float:
            rem = deadline - self.clock()
            if rem <= 0:
                raise TimeoutError
            return rem

        if valid is not None and not valid():
            raise Fault("stale_handle", 409)
        dev_path, d = await self._find_device(
            adapter_id, target, limit=min(10.0, _remaining())
        )
        # Verify the actual BlueZ AddressType matches the approved entry.
        actual_type = d.get("AddressType")
        if actual_type not in ("public", "random") or actual_type != address_type:
            raise Fault("not_approved", 403)
        if _is_dual_mode(d):
            raise Fault("dual_mode_unsupported", 409)
        if d.get("Connected"):
            # Never hijack or later drop an existing external BLE connection.
            raise Fault("busy", 409)
        if key in self.pending_connects:
            raise Fault("busy", 409)
        if valid is not None and not valid():
            raise Fault("stale_handle", 409)
        bond_created = False
        if pair and d.get("Paired") is False:
            bond_created = bool(
                await self.pair(
                    adapter_id, target, valid or (lambda: True), limit=_remaining()
                )
            )
        if valid is not None and not valid():
            raise Fault("stale_handle", 409)
        self.disconnect_cbs[key] = on_disconnect
        self.services_changed_cbs[key] = on_services_changed
        self.owned_connections.add(key)
        self._connecting.add(key)
        connect_call_returned = False
        try:
            await self.call(dev_path, DEVICE, "Connect", limit=_remaining())
            connect_call_returned = True
            if valid is not None and not valid():
                # Approval/state changed while Connect was in flight; keep ownership
                # and pending_connects so late completion stays tracked/quarantined.
                self.pending_connects.setdefault(key, self.clock())
                raise Fault("stale_handle", 409)
            self.pending_connects.pop(key, None)
            while True:
                if valid is not None and not valid():
                    raise Fault("stale_handle", 409)
                rem = _remaining()
                _, d = await self._find_device(adapter_id, target, limit=min(5.0, rem))
                if not d.get("Connected"):
                    raise Fault("gatt_failed", 409)
                if d.get("ServicesResolved"):
                    break
                sleep_for = min(0.1, deadline - self.clock())
                if sleep_for <= 0:
                    raise TimeoutError
                await asyncio.sleep(sleep_for)
            if not d.get("Connected") or not d.get("ServicesResolved"):
                raise TimeoutError
            tree = await self.services(
                adapter_id, target, refresh=True, limit=min(10.0, _remaining())
            )
            mtu = DEFAULT_MTU
            for svc in tree:
                for ch in svc["characteristics"]:
                    c_path = self.gatt_cache[key]["char_paths"].get(ch["handle"])
                    if c_path:
                        c_props = self.gatt_objects.get(c_path, {}).get(GATT_CHAR, {})
                        if type(c_props.get("MTU")) is int:
                            mtu = max(mtu, c_props["MTU"])
            return {
                "mtu": mtu,
                "paired": bool(d.get("Paired")),
                "bond_created": bond_created,
                "services_resolved": True,
            }
        except (TimeoutError, asyncio.CancelledError):
            if not connect_call_returned:
                self.pending_connects[key] = self.clock()
            self.disconnect_cbs.pop(key, None)
            self.services_changed_cbs.pop(key, None)
            raise
        except Fault as err:
            if err.code == "busy":
                self.owned_connections.discard(key)
            self.disconnect_cbs.pop(key, None)
            self.services_changed_cbs.pop(key, None)
            raise
        except BaseException:
            self.disconnect_cbs.pop(key, None)
            self.services_changed_cbs.pop(key, None)
            raise
        finally:
            self._connecting.discard(key)

    async def disconnect(self, adapter_id: str, address: str) -> bool:
        target = address.upper()
        key = (adapter_id, target)
        self.disconnect_cbs.pop(key, None)
        self.services_changed_cbs.pop(key, None)
        # Stop any notifications tracked for this device.
        for nkey in list(self.notify_paths):
            if nkey[0] == adapter_id and nkey[1] == target:
                char_path = self.notify_paths.pop(nkey)
                self.notify_cbs.pop((char_path, nkey[2]), None)
                self.notify_cbs_by_path.pop(char_path, None)
                with suppress(Fault, TimeoutError):
                    await self.call(char_path, GATT_CHAR, "StopNotify", limit=3.0)
        self.gatt_cache.pop(key, None)
        owned = key in self.owned_connections
        in_flight = key in self._connecting
        pending = (key in self.pending_connects) or in_flight
        if not owned:
            # Never disconnect an external app's BLE connection.
            return True
        try:
            found = await self._lookup_device(adapter_id, target)
        except (Fault, TimeoutError):
            # Device state is unknown; keep ownership so the slot remains quarantined.
            if in_flight:
                self.pending_connects.setdefault(key, self.clock())
            return False
        if found is None:
            if pending:
                self.pending_connects.setdefault(key, self.clock())
                return False
            self.owned_connections.discard(key)
            self.late_connected.discard(key)
            return True
        dev_path, d = found
        if _is_dual_mode(d):
            # Refuse whole-device Disconnect on dual-mode devices.
            if not bool(d.get("Connected")) and not pending:
                self.owned_connections.discard(key)
                self.late_connected.discard(key)
                return True
            if in_flight:
                self.pending_connects.setdefault(key, self.clock())
            return False
        if d.get("Connected"):
            try:
                await self.call(dev_path, DEVICE, "Disconnect", limit=5.0)
            except (Fault, TimeoutError):
                return False
            self.pending_connects.pop(key, None)
            self.late_connected.discard(key)
            self.owned_connections.discard(key)
            return True
        if pending:
            # Single immediate Connected=False while Connect is in flight or after a
            # Connect timeout does not prove BlueZ Connect failed; keep ownership.
            self.pending_connects.setdefault(key, self.clock())
            return False
        self.late_connected.discard(key)
        self.owned_connections.discard(key)
        return True

    async def services(
        self,
        adapter_id: str,
        address: str,
        refresh: bool = False,
        *,
        limit: float | None = None,
    ) -> list[dict]:
        target = address.upper()
        cached = self.gatt_cache.get((adapter_id, target))
        if cached and not refresh:
            return cached["tree"]
        dev_path, _ = await self._find_device(adapter_id, target, limit=limit)
        objects = await self.objects(limit=limit)
        prefix = dev_path + "/"
        svc_map: dict[str, dict] = {}
        char_paths: dict[int, str] = {}
        char_handles_by_path: dict[str, int] = {}
        desc_paths: dict[int, str] = {}
        seq = 1
        for path, ifaces in sorted(objects.items()):
            if not path.startswith(prefix) or GATT_SERVICE not in ifaces:
                continue
            sp = ifaces[GATT_SERVICE]
            handle = _path_handle(path, seq)
            seq += 1
            svc_map[path] = {
                "uuid": str(sp.get("UUID", "")).lower(),
                "handle": handle,
                "primary": bool(sp.get("Primary", True)),
                "characteristics": [],
            }
        char_map: dict[str, dict] = {}
        for path, ifaces in sorted(objects.items()):
            if not path.startswith(prefix) or GATT_CHAR not in ifaces:
                continue
            cp = ifaces[GATT_CHAR]
            svc_path = str(cp.get("Service", ""))
            svc = svc_map.get(svc_path)
            if not svc:
                continue
            handle = _path_handle(path, 100 + seq)
            seq += 1
            flags = [str(f) for f in (cp.get("Flags") or [])]
            ch = {
                "uuid": str(cp.get("UUID", "")).lower(),
                "handle": handle,
                "properties": flags,
                "descriptors": [],
            }
            svc["characteristics"].append(ch)
            char_map[path] = ch
            char_paths[handle] = path
            char_handles_by_path[path] = handle
        for path, ifaces in sorted(objects.items()):
            if not path.startswith(prefix) or GATT_DESC not in ifaces:
                continue
            dp = ifaces[GATT_DESC]
            ch_path = str(dp.get("Characteristic", ""))
            parent_ch = char_map.get(ch_path)
            if not parent_ch:
                continue
            handle = _path_handle(path, 200 + seq)
            seq += 1
            parent_ch["descriptors"].append(
                {"uuid": str(dp.get("UUID", "")).lower(), "handle": handle}
            )
            desc_paths[handle] = path
        tree = list(svc_map.values())
        self.gatt_cache[(adapter_id, target)] = {
            "tree": tree,
            "char_paths": char_paths,
            "char_handles_by_path": char_handles_by_path,
            "desc_paths": desc_paths,
        }
        return tree

    def _resolve_gatt_path(
        self,
        adapter_id: str,
        address: str,
        *,
        characteristic_handle: int | None = None,
        descriptor_handle: int | None = None,
    ) -> tuple[str, str]:
        cache = self.gatt_cache.get((adapter_id, address.upper()))
        require(cache is not None, "gatt_failed", 409)
        assert cache is not None
        if characteristic_handle is not None:
            path = cache["char_paths"].get(characteristic_handle)
            require(path is not None, "not_found", 404)
            return path, GATT_CHAR
        require(descriptor_handle is not None, "invalid_argument", 422)
        path = cache["desc_paths"].get(descriptor_handle)
        require(path is not None, "not_found", 404)
        return path, GATT_DESC

    async def read(
        self,
        adapter_id: str,
        address: str,
        *,
        characteristic_handle: int | None = None,
        descriptor_handle: int | None = None,
    ) -> bytes:
        path, iface = self._resolve_gatt_path(
            adapter_id,
            address,
            characteristic_handle=characteristic_handle,
            descriptor_handle=descriptor_handle,
        )
        body = await self.call(path, iface, "ReadValue", "a{sv}", [{}])
        return bytes.fromhex(_to_hex(body[0])) if body else b""

    async def write(
        self,
        adapter_id: str,
        address: str,
        value: bytes,
        response: bool,
        *,
        characteristic_handle: int | None = None,
        descriptor_handle: int | None = None,
    ) -> None:
        path, iface = self._resolve_gatt_path(
            adapter_id,
            address,
            characteristic_handle=characteristic_handle,
            descriptor_handle=descriptor_handle,
        )
        options = {}
        if iface == GATT_CHAR:
            options["type"] = Variant("s", "request" if response else "command")
        await self.call(path, iface, "WriteValue", "aya{sv}", [value, options])

    async def start_notify(
        self,
        adapter_id: str,
        address: str,
        characteristic_handle: int,
        callback: Callable[[str, bytes], None],
    ) -> None:
        target = address.upper()
        path, _ = self._resolve_gatt_path(
            adapter_id, target, characteristic_handle=characteristic_handle
        )
        self.notify_cbs[(path, characteristic_handle)] = callback
        self.notify_cbs_by_path[path] = (characteristic_handle, callback)
        self.notify_paths[(adapter_id, target, characteristic_handle)] = path
        try:
            await self.call(path, GATT_CHAR, "StartNotify")
        except BaseException:
            self.notify_cbs.pop((path, characteristic_handle), None)
            self.notify_cbs_by_path.pop(path, None)
            self.notify_paths.pop((adapter_id, target, characteristic_handle), None)
            raise

    async def stop_notify(
        self, adapter_id: str, address: str, characteristic_handle: int
    ) -> None:
        target = address.upper()
        key = (adapter_id, target, characteristic_handle)
        path = self.notify_paths.pop(key, None)
        if not path:
            path, _ = self._resolve_gatt_path(
                adapter_id, target, characteristic_handle=characteristic_handle
            )
        self.notify_cbs.pop((path, characteristic_handle), None)
        self.notify_cbs_by_path.pop(path, None)
        await self.call(path, GATT_CHAR, "StopNotify")

    async def pair(
        self,
        adapter_id: str,
        address: str,
        valid: Callable[[], bool],
        *,
        limit: float | None = None,
    ) -> bool:
        target = address.upper()
        call_limit = 30.0 if limit is None else max(0.01, float(limit))
        dev_path, d = await self._find_device(
            adapter_id, target, limit=min(10.0, call_limit)
        )
        if d.get("Paired") is not False:
            return False
        async with self.lock:
            if not self.agent:
                await self.call(
                    "/org/bluez",
                    AGENT_MANAGER,
                    "RegisterAgent",
                    "os",
                    [BLE_AGENT, "NoInputNoOutput"],
                    limit=min(10.0, call_limit),
                )
                self.agent = True
        require(valid(), "stale_handle", 409)
        self.allowed_agent[dev_path] = valid
        try:
            await self.call(dev_path, DEVICE, "Pair", limit=call_limit)
            return True
        finally:
            self.allowed_agent.pop(dev_path, None)

    async def unpair(
        self,
        adapter_id: str,
        address: str,
        valid: Callable[[], bool] | None = None,
    ) -> None:
        target = address.upper()
        adapter_path = self._adapter_path(adapter_id)
        dev_path, d = await self._find_device(adapter_id, target)
        if _is_dual_mode(d):
            raise Fault("dual_mode_unsupported", 409)
        if (adapter_id, target) not in self.owned_connections and d.get("Connected"):
            raise Fault("busy", 409)
        if d.get("Paired") is not True:
            raise Fault("bond_not_owned", 409)
        if valid is not None and not valid():
            raise Fault("stale_handle", 409)
        await self.call(adapter_path, ADAPTER, "RemoveDevice", "o", [dev_path])

    async def clear_cache(self, adapter_id: str, address: str) -> list[dict]:
        self.gatt_cache.pop((adapter_id, address.upper()), None)
        return await self.services(adapter_id, address, refresh=True)

    async def close(self) -> None:
        for aid in list(self.scanning | self.scan_uncertain):
            await self.stop_scan(aid)
        self.allowed_agent.clear()
        self.disconnect_cbs.clear()
        self.services_changed_cbs.clear()
        self.notify_cbs.clear()
        self.notify_cbs_by_path.clear()
        self.notify_paths.clear()
        self.owned_connections.clear()
        if self.bus:
            self.bus.disconnect()
            self.bus = None
