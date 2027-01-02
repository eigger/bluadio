"""BlueZ system bus client. No default agent. Turns adapters on, never off."""

import asyncio
import hashlib
import time
from collections import deque
from collections.abc import Callable, Iterable
from contextlib import suppress
from pathlib import Path

from dbus_fast import BusType, Message, MessageType, Variant
from dbus_fast.aio import MessageBus

from .avrcp import AVRCP_MAX_RAW, MPRIS_TO_COMMAND, normalize_volume
from .device_info import bluetooth_device_info
from .ledger import Fault, require

BLUEZ = "org.bluez"
DBUS = "org.freedesktop.DBus"
ADAPTER = BLUEZ + ".Adapter1"
DEVICE = BLUEZ + ".Device1"
MEDIA = BLUEZ + ".MediaTransport1"
MEDIA_IFACE = BLUEZ + ".Media1"
MEDIA_CONTROL = BLUEZ + ".MediaControl1"
BATTERY = BLUEZ + ".Battery1"
MPRIS_PLAYER = "org.mpris.MediaPlayer2.Player"
MPRIS_PATH = "/org/bluadio/mpris"
SOURCE = "0000110a-0000-1000-8000-00805f9b34fb"
SINK = "0000110b-0000-1000-8000-00805f9b34fb"
BATTERY_SERVICE = "0000180f-0000-1000-8000-00805f9b34fb"
AVRCP_UUIDS = (
    "0000110c-0000-1000-8000-00805f9b34fb",
    "0000110e-0000-1000-8000-00805f9b34fb",
    "0000110f-0000-1000-8000-00805f9b34fb",
)
HID_CLASSIC = "00001124-0000-1000-8000-00805f9b34fb"
HID_HOGP = "00001812-0000-1000-8000-00805f9b34fb"
HID_UUIDS = (HID_CLASSIC, HID_HOGP)
HID_ICONS = frozenset({"input-mouse", "input-keyboard", "input-gaming", "input-tablet"})
AUDIO_ICONS = frozenset(
    {"audio-headset", "audio-headphones", "audio-card", "audio-speakers"}
)
HSP_HS = "00001108-0000-1000-8000-00805f9b34fb"
HSP_AG = "00001112-0000-1000-8000-00805f9b34fb"
HFP_HF = "0000111e-0000-1000-8000-00805f9b34fb"
HFP_AG = "0000111f-0000-1000-8000-00805f9b34fb"
AUDIO_INPUT_UUIDS = (HFP_HF, HSP_HS)
AUDIO_INPUT_GATEWAY_UUIDS = (HFP_AG, HSP_AG)
AGENT = "/org/bluadio/agent"
PIN_AGENT = "/org/bluadio/agent/pin"
SEARCH = 12
LIMIT = 32  # For the search and Pair. Ending them must fit in the 55 s job.


NOTED = ("Paired", "Connected", "ServicesResolved")
DEVICE_NOTED = ("Paired", "Connected", "UUIDs", "Name")
STEPS = (
    "Pair",
    "CancelPairing",
    "Connect",
    "ConnectProfile",
    "DisconnectProfile",
    "Disconnect",
    "RemoveDevice",
)


def ending(path: str) -> str:
    """The last two address parts, as Home Assistant shows them."""
    return path.rsplit("/dev_", 1)[-1][-5:].replace("_", ":")


def props(values: dict) -> dict:
    return {k: v.value for k, v in values.items()}


def transport(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    try:
        parts = (
            (Path("/sys/class/bluetooth") / name / "device").resolve(strict=True).parts
        )
    except OSError:
        return "unknown"
    if any(p.startswith("usb") for p in parts):
        return "usb"
    return "onboard" if "platform" in parts else "unknown"


def _is_audio_hint(d: dict, uuids: Iterable[str]) -> bool:
    """Detect audio capability from UUIDs, Classic CoD, Icon, or BLE Appearance."""
    uuids_lower = {str(u).lower() for u in uuids}
    if (
        SINK in uuids_lower
        or any(u in uuids_lower for u in AUDIO_INPUT_UUIDS)
        or any(u in uuids_lower for u in AVRCP_UUIDS)
    ):
        return True
    device_class = d.get("Class")
    if type(device_class) is int and (device_class & 0x1F00) == 0x400:
        return True
    icon = d.get("Icon")
    if isinstance(icon, str) and icon in AUDIO_ICONS:
        return True
    appearance = d.get("Appearance")
    return type(appearance) is int and 0x0840 <= appearance <= 0x087F


def _is_hid_hint(d: dict, uuids: Iterable[str]) -> bool:
    """Detect HID capability from UUIDs, BLE Appearance, Icon, or Classic CoD."""
    if any(str(u).lower() in HID_UUIDS for u in uuids):
        return True
    appearance = d.get("Appearance")
    if type(appearance) is int and 0x03C0 <= appearance <= 0x03FF:
        return True
    icon = d.get("Icon")
    if isinstance(icon, str) and icon in HID_ICONS:
        return True
    device_class = d.get("Class")
    return type(device_class) is int and (device_class & 0x1F00) == 0x500


def _mpris_path(adapter_path: str) -> str:
    return f"{MPRIS_PATH}/{adapter_path.rsplit('/', 1)[-1]}"


def _discovery_filter(include_all: bool) -> dict[str, Variant]:
    if include_all:
        return {
            "Transport": Variant("s", "auto"),
            "DuplicateData": Variant("b", True),
        }
    return {"Transport": Variant("s", "bredr")}


async def settle(operation: asyncio.Task) -> None:
    try:
        await asyncio.shield(operation)
    except asyncio.CancelledError as exc:
        # A second cancellation cannot prove that the remote operation completed.
        operation.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        raise TimeoutError from exc


class BlueZ:
    def __init__(self) -> None:
        self.bus: MessageBus | None = None
        self.lock = asyncio.Lock()
        self.owner = ""
        self.agent = False
        self.allowed: dict[str, Callable[[], bool]] = {}
        self.device_allowed: dict[str, Callable[[], bool]] = {}
        self.paths: dict[str, str] = {}
        self.adapter_addresses: dict[str, str] = {}
        self.adapter_gateway: dict[str, bool] = {}
        self.devices: dict[str, dict] = {}
        self._device_seqs: dict[str, int] = {}
        self.media_controls: dict[str, bool] = {}
        self._media_control_seqs: dict[str, int] = {}
        self.batteries: dict[str, dict] = {}
        self.volumes: dict[str, dict] = {}
        self.avrcp_adapters: set[str] = set()
        self.avrcp_uncertain: set[str] = set()
        self.avrcp_paths: dict[str, str] = {}
        self.avrcp_status: dict[str, str] = {}
        self._signal_seq: int = 0
        self._device_observer: Callable[[dict], None] | None = None
        self.observers: dict[str, Callable[[dict], None]] = {}
        self.scan_include_all: dict[str, bool] = {}
        self._applied_include_all: dict[str, bool] = {}
        self._filter_tasks: dict[str, asyncio.Task[None]] = {}
        self.delays: dict[str, dict] = {}
        self.delay_devices: dict[str, str] = {}
        self.closed_delays: deque[dict] = deque(maxlen=4)
        self.listed = False  # BlueZ has answered, even if it had no adapter.
        self.trace: Callable[[str, dict], None] | None = None
        self.repeated = ("", "")
        self.shared: Callable[[str, str], bool] | None = None
        self.bond_shared: Callable[[str, str], bool] | None = None
        self.last_shared_profile_released: set[tuple[str, str]] = set()

    async def call(
        self,
        path: str,
        interface: str,
        member: str,
        sig: str = "",
        body: list | None = None,
        dest: str = BLUEZ,
        limit: float | None = None,
    ) -> list:
        if not self.bus or not self.bus.connected:
            raise Fault("adapter_unavailable")
        msg = Message(
            destination=self.owner if dest == BLUEZ and self.owner else dest,
            path=path,
            interface=interface,
            member=member,
            signature=sig,
            body=body or [],
        )
        async with asyncio.timeout(
            limit or (18 if member in ("ConnectProfile", "Connect") else 5)
        ):
            reply = await self.bus.call(msg)
        if not reply:
            raise TimeoutError
        if reply.message_type != MessageType.METHOD_RETURN:
            if (
                member in ("ConnectProfile", "Connect")
                and reply.sender == self.owner
                and reply.error_name == "org.bluez.Error.AlreadyConnected"
            ):
                self.note(member, path, body, "")
                return []
            self.note(member, path, body, str(reply.error_name))
            if member in ("Pair", "ConnectProfile", "Connect") and (
                reply.sender != self.owner
                or reply.error_name
                in ("org.freedesktop.DBus.Error.NoReply", "org.bluez.Error.InProgress")
            ):
                raise TimeoutError
            raise Fault("pairing_rejected" if member == "Pair" else "disconnected")
        self.note(member, path, body, "")
        return reply.body

    def tell(self, kind: str, **data: object) -> None:
        if self.trace:
            self.trace("bluetooth." + kind, data)

    def note(self, member: str, path: str, body: list | None, error: str) -> None:
        """The API joins many reasons in one code, so keep the original here."""
        if member == "RemoveDevice" and body:
            path = body[0]
        if member in STEPS:
            result = f"failed: {error}" if error else "done"
            print(f"Bluetooth {member} {ending(path)} {result}", flush=True)
            self.tell("call", method=member, device=ending(path), error=error or None)
        elif error or member in ("StartDiscovery", "StopDiscovery", "Set"):
            # A stopped BlueZ fails the same way every few seconds.
            if not error or (member, error) != self.repeated:
                self.tell("call", method=member, error=error or None)
            self.repeated = (member, error)

    async def open(self) -> None:
        async with self.lock:
            had_owner = bool(self.owner)
            if not self.bus or not self.bus.connected:
                self.bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
                self.bus.add_message_handler(self.handle)
                self.owner = ""
                self.agent = False
                await self.call(
                    "/org/freedesktop/DBus",
                    DBUS,
                    "AddMatch",
                    "s",
                    ["type='signal',sender='org.bluez'"],
                    DBUS,
                )
            owner = (
                await self.call(
                    "/org/freedesktop/DBus", DBUS, "GetNameOwner", "s", [BLUEZ], DBUS
                )
            )[0]
            if owner != self.owner:
                self.agent = False
                self.allowed.clear()
                self.device_allowed.clear()
                for path in list(self.delays):
                    self.end_delay(path)
                self.batteries.clear()
                self._device_seqs.clear()
                self.media_controls.clear()
                self._media_control_seqs.clear()
                self.volumes.clear()
                self.avrcp_adapters.clear()
                self.avrcp_uncertain.clear()
                self.avrcp_paths.clear()
                self.avrcp_status.clear()
                self.owner = owner
                if had_owner:
                    self._signal_seq += 1
                    self._notify_device(
                        {"type": "bluez_restarted", "signal_seq": self._signal_seq}
                    )

    def set_device_observer(self, callback: Callable[[dict], None] | None) -> None:
        self._device_observer = callback

    def _notify_device(self, payload: dict) -> None:
        if self._device_observer:
            self._device_observer(payload)

    def _device_identity(self, path: str) -> tuple[str, str] | None:
        info = self.devices.get(path)
        if not info:
            return None
        addr = info.get("Address")
        adapter_path = info.get("Adapter")
        if not addr or not adapter_path:
            return None
        for aid, apath in self.paths.items():
            if apath == adapter_path:
                return aid, str(addr).upper()
        return None

    @staticmethod
    def _parse_battery(values: dict) -> tuple[int | None, str | None, bool]:
        raw_pct = values.get("Percentage")
        pct = raw_pct if type(raw_pct) is int and 0 <= raw_pct <= 100 else None
        raw_src = values.get("Source")
        src = (
            raw_src
            if isinstance(raw_src, str) and raw_src
            else ("bluez_battery1" if pct is not None else None)
        )
        return pct, src, pct is not None

    def _record_battery(
        self,
        path: str,
        values: dict,
        invalid=(),
        *,
        from_snapshot: bool = False,
        snapshot_seq: int = 0,
    ) -> None:
        prev = self.batteries.get(path)
        if from_snapshot and prev is not None and prev["seq"] > snapshot_seq:
            return
        if "Percentage" in values:
            pct, src, available = self._parse_battery(values)
        elif "Percentage" in invalid:
            pct, src, available = None, None, False
        elif "Source" in values and prev is not None:
            raw_src = values["Source"]
            pct = prev["percentage"]
            available = prev["available"]
            src = (
                raw_src
                if isinstance(raw_src, str) and raw_src
                else ("bluez_battery1" if available else None)
            )
        else:
            return
        if from_snapshot:
            seq = snapshot_seq
        else:
            self._signal_seq += 1
            seq = self._signal_seq
        changed = prev is None or (
            prev["percentage"],
            prev["source"],
            prev["available"],
        ) != (pct, src, available)
        self.batteries[path] = {
            "percentage": pct,
            "source": src,
            "available": available,
            "seq": seq,
        }
        if not from_snapshot and changed:
            ident = self._device_identity(path)
            if ident:
                aid, addr = ident
                self._notify_device(
                    {
                        "type": "battery_changed",
                        "adapter_id": aid,
                        "address": addr,
                        "percentage": pct,
                        "source": src,
                        "available": available,
                        "signal_seq": seq,
                    }
                )

    def _select_volume(self, device_path: str) -> tuple[str, dict] | None:
        selected: tuple[int, str, dict] | None = None
        for t_path, row in self.volumes.items():
            if (
                row["device"] == device_path
                and row.get("active", True)
                and row["available"]
            ):
                key = (int(row["seq"]), t_path)
                if selected is None or key > (selected[0], selected[1]):
                    selected = (key[0], key[1], row)
        if selected is None:
            return None
        return selected[1], selected[2]

    def _emit_volume_transition(
        self,
        device_path: str,
        before: tuple[str, dict] | None,
        seq: int,
    ) -> None:
        after = self._select_volume(device_path)
        before_path = before[0] if before is not None else None
        before_state = (
            (True, before[1]["raw_volume"]) if before is not None else (False, None)
        )
        if after is not None:
            after_path, after_row = after
            if after_path != before_path and int(after_row["seq"]) < seq:
                after_row["seq"] = seq
            raw: int | None = after_row["raw_volume"]
            avail = True
            emit_seq = int(after_row["seq"])
            after_state: tuple[bool, int | None] = (True, raw)
        else:
            raw = None
            avail = False
            emit_seq = seq
            after_state = (False, None)
        if after_state == before_state:
            return
        ident = self._device_identity(device_path)
        if ident:
            aid, addr = ident
            self._notify_device(
                {
                    "type": "avrcp_volume_changed",
                    "adapter_id": aid,
                    "address": addr,
                    "raw_volume": raw,
                    "volume": normalize_volume(raw) if raw is not None else None,
                    "available": avail,
                    "signal_seq": emit_seq,
                }
            )

    def _record_volume(
        self,
        path: str,
        values: dict,
        invalid=(),
        *,
        from_added: bool = False,
        from_snapshot: bool = False,
        snapshot_seq: int = 0,
    ) -> None:
        prev = self.volumes.get(path)
        if from_snapshot and prev is not None and prev["seq"] > snapshot_seq:
            return
        require_identity = (
            from_added or from_snapshot or prev is None or not prev.get("active", True)
        )
        if require_identity:
            valid_source = str(values.get("UUID", "")).lower() == SOURCE and bool(
                values.get("Device")
            )
            if not valid_source:
                if prev is not None and (from_added or from_snapshot):
                    prev_dev = prev["device"]
                    before = self._select_volume(prev_dev) if prev_dev else None
                    if from_snapshot:
                        tomb_seq = snapshot_seq
                    else:
                        self._signal_seq += 1
                        tomb_seq = self._signal_seq
                    self.volumes[path] = {
                        "device": prev_dev,
                        "raw_volume": None,
                        "available": False,
                        "seq": tomb_seq,
                        "active": False,
                    }
                    if prev_dev:
                        self._emit_volume_transition(prev_dev, before, tomb_seq)
                return
            device_path = str(values["Device"])
        else:
            assert prev is not None
            if "UUID" in values and str(values["UUID"]).lower() != SOURCE:
                prev_dev = prev["device"]
                before = self._select_volume(prev_dev) if prev_dev else None
                self._signal_seq += 1
                tomb_seq = self._signal_seq
                self.volumes[path] = {
                    "device": prev_dev,
                    "raw_volume": None,
                    "available": False,
                    "seq": tomb_seq,
                    "active": False,
                }
                if prev_dev:
                    self._emit_volume_transition(prev_dev, before, tomb_seq)
                return
            device_path = str(values.get("Device") or prev["device"])
        if "Volume" in values:
            raw_val = values["Volume"]
            if type(raw_val) is not int or not 0 <= raw_val <= AVRCP_MAX_RAW:
                if from_added or from_snapshot:
                    raw: int | None = None
                    available = False
                else:
                    # Ignore malformed/out-of-range readings without wiping prior valid state.
                    return
            else:
                raw = raw_val
                available = True
        elif "Volume" in invalid:
            raw = None
            available = False
        elif from_added or from_snapshot:
            raw = None
            available = False
        elif prev is not None:
            raw, available = prev["raw_volume"], prev["available"]
        else:
            return
        prev_dev_changed = (
            not from_snapshot
            and prev is not None
            and bool(prev["device"])
            and prev["device"] != device_path
        )
        before_old = (
            self._select_volume(prev["device"])
            if prev_dev_changed and prev is not None
            else None
        )
        before = self._select_volume(device_path) if not from_snapshot else None
        if from_snapshot:
            seq = snapshot_seq
        else:
            self._signal_seq += 1
            seq = self._signal_seq
        self.volumes[path] = {
            "device": device_path,
            "raw_volume": raw,
            "available": available,
            "seq": seq,
            "active": True,
            "state": None
            if "State" in invalid
            else values.get(
                "State",
                None
                if from_snapshot or from_added
                else prev.get("state")
                if prev
                else None,
            ),
            "uuid": None
            if "UUID" in invalid
            else str(values["UUID"]).lower()
            if "UUID" in values
            else prev.get("uuid")
            if prev
            else None,
        }
        if not from_snapshot:
            if prev_dev_changed and prev is not None:
                self._emit_volume_transition(prev["device"], before_old, seq)
            self._emit_volume_transition(device_path, before, seq)
            # A2DP can become writable without a change to absolute volume.
            if (prev or {}).get("state") != self.volumes[path]["state"]:
                ident = self._device_identity(device_path)
                if ident:
                    self._notify_device(
                        {
                            "type": "avrcp_transport_state",
                            "adapter_id": ident[0],
                            "address": ident[1],
                        }
                    )

    def can_write_device_volume(self, adapter_id: str, address: str) -> bool:
        root = self.paths.get(adapter_id)
        if not root or not self.owner:
            return False
        matches = []
        for path, row in self.volumes.items():
            device = self.devices.get(row.get("device") or "", {})
            if (
                device.get("Adapter") == root
                and str(device.get("Address", "")).upper() == address.upper()
                and device.get("Connected") is True
                and row.get("active", True)
                and row.get("uuid") == SOURCE
                and row.get("state") == "active"
            ):
                matches.append((path, row))
        return len(matches) == 1 and matches[0][1].get("available") is True

    @staticmethod
    def _write_volume_target(
        objects: dict, root: str, address: str
    ) -> tuple[str, str, int] | None:
        devices = []
        for path, interfaces in objects.items():
            device = interfaces.get(DEVICE, {})
            if (
                device.get("Adapter") is not None
                and device["Adapter"].value == root
                and device.get("Address") is not None
                and str(device["Address"].value).upper() == address.upper()
                and device.get("Connected") is not None
                and device["Connected"].value is True
            ):
                devices.append(path)
        if len(devices) != 1:
            return None
        matches = []
        for path, interfaces in objects.items():
            media = interfaces.get(MEDIA, {})
            if (
                media.get("Device") is not None
                and media["Device"].value == devices[0]
                and media.get("UUID") is not None
                and str(media["UUID"].value).lower() == SOURCE
                and media.get("State") is not None
                and media["State"].value == "active"
            ):
                matches.append((path, media.get("Volume")))
        if len(matches) != 1:
            return None
        path, volume = matches[0]
        if (
            volume is None
            or volume.signature != "q"
            or type(volume.value) is not int
            or not 0 <= volume.value <= AVRCP_MAX_RAW
        ):
            return None
        return devices[0], path, volume.value

    async def write_device_volume(
        self,
        adapter_id: str,
        address: str,
        raw_volume: int,
        *,
        valid: Callable[[], bool],
        before_write: Callable[[], None],
    ) -> int:
        require(type(raw_volume) is int and 0 <= raw_volume <= AVRCP_MAX_RAW)
        root, owner = self.paths.get(adapter_id), self.owner
        require(
            bool(root and owner and self.bus and self.bus.connected),
            "adapter_unavailable",
            409,
        )
        assert root is not None
        seq = self._signal_seq
        objects = await self.objects()
        target = self._write_volume_target(objects, root, address)
        require(
            self.owner == owner and self.paths.get(adapter_id) == root and valid(),
            "disconnected",
            409,
        )
        require(
            target is not None and self._signal_seq == seq, "avrcp_unavailable", 409
        )
        assert target is not None
        device_path, transport_path, _ = target
        before_write()
        require(
            self.owner == owner and self.paths.get(adapter_id) == root and valid(),
            "disconnected",
            409,
        )
        try:
            await self.call(
                transport_path,
                DBUS + ".Properties",
                "Set",
                "ssv",
                [MEDIA, "Volume", Variant("q", raw_volume)],
                dest=owner,
            )
            if self.owner != owner or self.paths.get(adapter_id) != root or not valid():
                raise Fault("outcome_unknown", 409)
            after_seq = self._signal_seq
            after = await self.objects()
            current = self._write_volume_target(after, root, address)
            if (
                self.owner != owner
                or self.paths.get(adapter_id) != root
                or not valid()
                or self._signal_seq != after_seq
                or current is None
                or current[:2] != (device_path, transport_path)
            ):
                raise Fault("outcome_unknown", 409)
            self._record_volume(transport_path, props(after[transport_path][MEDIA]))
            return current[2]
        except (TimeoutError, asyncio.CancelledError):
            raise Fault("outcome_unknown", 409) from None
        except Fault as exc:
            if exc.code == "outcome_unknown":
                raise
            raise Fault("outcome_unknown", 409) from exc

    def avrcp_volume_snapshot(self, adapter_id: str, address: str) -> dict | None:
        root = self.paths.get(adapter_id)
        if not root:
            return None
        target = address.upper()
        matches: list[tuple[bool, int, str, dict]] = []
        for t_path, row in self.volumes.items():
            if not row["device"]:
                continue
            info = self.devices.get(row["device"], {})
            if (
                info.get("Adapter") == root
                and str(info.get("Address", "")).upper() == target
            ):
                matches.append(
                    (
                        bool(row.get("active", True) and row["available"]),
                        int(row["seq"]),
                        t_path,
                        row,
                    )
                )
        if not matches:
            return None
        # Prefer active transport with highest sequence; otherwise newest tombstone.
        matches.sort(key=lambda item: (item[0], item[1]), reverse=True)
        _, seq, t_path, row = matches[0]
        raw = row["raw_volume"]
        return {
            "transport": t_path,
            "raw_volume": raw,
            "volume": normalize_volume(raw) if raw is not None else None,
            "available": bool(row["available"]),
            "signal_seq": seq,
        }

    def _emit_device_changed(self, path: str, seq: int) -> None:
        ident = self._device_identity(path)
        if not ident:
            return
        aid, addr = ident
        d = self.devices.get(path, {})
        self._notify_device(
            {
                "type": "device_changed",
                "adapter_id": aid,
                "address": addr,
                "paired": bool(d.get("Paired")),
                "connected": bool(d.get("Connected")),
                "name": d.get("Name", ""),
                "uuids": list(d.get("UUIDs", [])),
                "signal_seq": seq,
            }
        )

    def device_metadata(self, adapter_id: str, address: str) -> dict[str, str]:
        """Return passive Bluetooth metadata from cached Device1 properties."""
        root = self.paths.get(adapter_id)
        if not root:
            return {}
        target = address.upper()
        for d in self.devices.values():
            if d.get("Adapter") == root and str(d.get("Address", "")).upper() == target:
                return bluetooth_device_info(d)
        return {}

    def device_snapshot(self, adapter_id: str, address: str) -> dict | None:
        root = self.paths.get(adapter_id)
        if not root:
            return None
        target = address.upper()
        for path, d in self.devices.items():
            if d.get("Adapter") == root and str(d.get("Address", "")).upper() == target:
                bat = self.batteries.get(path)
                snapshot = {
                    "paired": bool(d.get("Paired")),
                    "connected": bool(d.get("Connected")),
                    "name": d.get("Name", ""),
                    "uuids": list(d.get("UUIDs", [])),
                    "battery_percentage": bat["percentage"] if bat else None,
                    "battery_source": bat["source"] if bat else None,
                    "battery_available": bool(bat and bat["available"]),
                    "signal_seq": bat["seq"] if bat else self._signal_seq,
                }
                if meta := bluetooth_device_info(d):
                    snapshot["device_info"] = meta
                return snapshot
        return None

    def end_delay(self, path: str) -> None:
        if row := self.delays.pop(path, None):
            self.delay_devices.pop(path, None)
            row["state"] = "closed"
            self.closed_delays.appendleft(row)

    def observe_delay(
        self, path: str, values: dict, invalid=(), *, snapshot=False
    ) -> None:
        row = self.delays.get(path)
        new = row is None
        if row is None:
            # BlueZ exposes the local endpoint UUID. Only track outgoing A2DP.
            if values.get("UUID", "").lower() != SOURCE or not values.get("Device"):
                return
            self.delay_devices[path] = values["Device"]
            row = self.delays[path] = {
                "device": ending(values["Device"]),
                "state": "unknown",
                "reporting": "unknown",
                "initial_ms": None,
                "current_ms": None,
                "changes": [],
            }
        row["state"] = values.get("State", row["state"])
        if "Delay" in values:
            value = values["Delay"] / 10
        elif snapshot or "Delay" in invalid:
            value = None
        else:
            return
        if value == row["current_ms"] and not new:
            return
        if value is not None:
            row["reporting"] = "available"
            if row["initial_ms"] is None:
                row["initial_ms"] = value
            else:
                self.record_change(row, value)
        elif row["current_ms"] is not None:
            self.record_change(row, None)
        row["current_ms"] = value
        self.tell("delay", **row)

    @staticmethod
    def record_change(row: dict, value: float | None) -> None:
        row["changes"].append({"at": time.time(), "ms": value, "state": row["state"]})
        del row["changes"][:-16]

    def _mpris_props(self, adapter_path: str) -> dict[str, Variant]:
        return {
            "CanPlay": Variant("b", True),
            "CanPause": Variant("b", True),
            "CanGoNext": Variant("b", True),
            "CanGoPrevious": Variant("b", True),
            "CanControl": Variant("b", True),
            "PlaybackStatus": Variant(
                "s", self.avrcp_status.get(adapter_path, "Stopped")
            ),
            "Identity": Variant("s", "Bluadio"),
        }

    def set_avrcp_playback_status(self, adapter_id: str, playback: str) -> None:
        """Update and broadcast MPRIS PlaybackStatus for toggle Play/Pause speakers."""
        adapter_path = self.paths.get(adapter_id)
        if not adapter_path:
            return
        status = (
            "Playing"
            if playback == "playing"
            else "Paused"
            if playback == "paused"
            else "Stopped"
        )
        if self.avrcp_status.get(adapter_path) == status:
            return
        self.avrcp_status[adapter_path] = status
        mpris_path = _mpris_path(adapter_path)
        if (
            adapter_path in self.avrcp_adapters
            and mpris_path in self.avrcp_paths
            and self.bus
            and self.bus.connected
        ):
            with suppress(Exception):
                self.bus.send(
                    Message.new_signal(
                        mpris_path,
                        "org.freedesktop.DBus.Properties",
                        "PropertiesChanged",
                        "sa{sv}as",
                        [
                            MPRIS_PLAYER,
                            {"PlaybackStatus": Variant("s", status)},
                            [],
                        ],
                    )
                )

    def handle(self, message: Message) -> Message | None:
        if (
            message.message_type == MessageType.METHOD_CALL
            and message.interface == "org.freedesktop.DBus.Properties"
            and message.path
            and message.path in self.avrcp_paths
        ):
            if not self.owner or message.sender != self.owner:
                return Message.new_error(
                    message,
                    "org.freedesktop.DBus.Error.AccessDenied",
                    "Only BlueZ may query the AVRCP player.",
                )
            props_map = self._mpris_props(self.avrcp_paths[message.path])
            if message.member == "GetAll":
                return Message.new_method_return(message, "a{sv}", [props_map])
            if message.member == "Get" and len(message.body) == 2:
                val = props_map.get(message.body[1])
                if val is not None:
                    return Message.new_method_return(message, "v", [val])
                return Message.new_error(
                    message,
                    "org.freedesktop.DBus.Error.InvalidArgs",
                    "Unknown MPRIS property.",
                )
        if (
            message.message_type == MessageType.METHOD_CALL
            and message.interface == MPRIS_PLAYER
            and message.path
            and (
                message.path == MPRIS_PATH or message.path.startswith(MPRIS_PATH + "/")
            )
        ):
            if not self.owner or message.sender != self.owner:
                return Message.new_error(
                    message,
                    "org.freedesktop.DBus.Error.AccessDenied",
                    "Only BlueZ may invoke the AVRCP player.",
                )
            adapter_path = self.avrcp_paths.get(message.path)
            if not adapter_path or adapter_path not in self.avrcp_adapters:
                return Message.new_error(
                    message,
                    "org.freedesktop.DBus.Error.ServiceUnknown",
                    "AVRCP player is not active.",
                )
            mapped = MPRIS_TO_COMMAND.get(message.member or "")
            if mapped:
                aid = next(
                    (a for a, p in self.paths.items() if p == adapter_path),
                    None,
                )
                active = [
                    dev_path
                    for dev_path, connected in self.media_controls.items()
                    if connected
                    and self.devices.get(dev_path, {}).get("Adapter") == adapter_path
                    and self.devices.get(dev_path, {}).get("Connected") is True
                ]
                self._signal_seq += 1
                if len(active) == 1:
                    ident = self._device_identity(active[0])
                    if ident:
                        dev_aid, addr = ident
                        self._notify_device(
                            {
                                "type": "avrcp_command",
                                "command": mapped,
                                "device_path": active[0],
                                "adapter_id": dev_aid,
                                "address": addr,
                                "verified_source": True,
                                "signal_seq": self._signal_seq,
                            }
                        )
                        return Message.new_method_return(message)
                self._notify_device(
                    {
                        "type": "avrcp_command",
                        "command": mapped,
                        "device_path": None,
                        "adapter_id": aid,
                        "verified_source": False,
                        "multiple_candidates": len(active) > 1,
                        "signal_seq": self._signal_seq,
                    }
                )
                return Message.new_method_return(message)
            return Message.new_error(
                message,
                "org.freedesktop.DBus.Error.UnknownMethod",
                "Unsupported MPRIS command.",
            )
        if not self.owner or message.sender != self.owner:
            return None
        if (
            message.message_type == MessageType.METHOD_CALL
            and message.path == AGENT
            and message.interface == BLUEZ + ".Agent1"
        ):
            if message.member in ("Cancel", "Release"):
                if message.member == "Release":
                    self.agent = False
                return Message.new_method_return(message)
            if message.body:
                valid = self.allowed.get(message.body[0])
                dev_valid = self.device_allowed.get(message.body[0])
                if (
                    valid
                    and valid()
                    and (
                        message.member == "RequestAuthorization"
                        or (
                            message.member == "AuthorizeService"
                            and message.body[1:] == [SINK]
                        )
                    )
                ):
                    self.tell("request", method=message.member, allowed=True)
                    return Message.new_method_return(message)
                if (
                    dev_valid
                    and dev_valid()
                    and message.member in ("RequestAuthorization", "AuthorizeService")
                ):
                    self.tell("request", method=message.member, allowed=True)
                    return Message.new_method_return(message)
            print(f"Bluetooth {message.member} refused", flush=True)
            self.tell("request", method=message.member, allowed=False)
            return Message.new_error(
                message,
                "org.bluez.Error.Rejected",
                "Only approved Just Works pairing is supported.",
            )
        if message.message_type != MessageType.SIGNAL:
            return None
        if message.member == "InterfacesAdded":
            path, interfaces = message.body
            if MEDIA in interfaces:
                media_props = props(interfaces[MEDIA])
                self.observe_delay(path, media_props, snapshot=True)
                self._record_volume(path, media_props, from_added=True)
            if DEVICE in interfaces:
                self.update(path, props(interfaces[DEVICE]))
                self._signal_seq += 1
                self._device_seqs[path] = self._signal_seq
                self._emit_device_changed(path, self._signal_seq)
            if MEDIA_CONTROL in interfaces:
                mc_props = props(interfaces[MEDIA_CONTROL])
                self._signal_seq += 1
                self._media_control_seqs[path] = self._signal_seq
                self.media_controls[path] = bool(mc_props.get("Connected"))
            if BATTERY in interfaces:
                self._record_battery(path, props(interfaces[BATTERY]))
        elif (
            message.member == "PropertiesChanged"
            and message.body[0] == MEDIA
            and message.path
        ):
            media_props = props(message.body[1])
            self.observe_delay(message.path, media_props, message.body[2])
            self._record_volume(message.path, media_props, message.body[2])
        elif (
            message.member == "PropertiesChanged"
            and message.body[0] == MEDIA_CONTROL
            and message.path
        ):
            mc_delta = props(message.body[1])
            mc_invalid = message.body[2]
            if "Connected" in mc_delta or "Connected" in mc_invalid:
                self._signal_seq += 1
                self._media_control_seqs[message.path] = self._signal_seq
                self.media_controls[message.path] = (
                    bool(mc_delta["Connected"]) if "Connected" in mc_delta else False
                )
        elif (
            message.member == "PropertiesChanged"
            and message.body[0] == BATTERY
            and message.path
        ):
            self._record_battery(message.path, props(message.body[1]), message.body[2])
        elif (
            message.member == "PropertiesChanged"
            and message.body[0] == DEVICE
            and message.path
        ):
            delta = props(message.body[1])
            self.update(message.path, delta, message.body[2])
            if delta.get("Connected") is False:
                if message.path in self.batteries:
                    self._signal_seq += 1
                    self.batteries[message.path] = {
                        "percentage": None,
                        "source": None,
                        "available": False,
                        "seq": self._signal_seq,
                    }
                for vpath, vrow in list(self.volumes.items()):
                    if vrow["device"] == message.path:
                        self._signal_seq += 1
                        self.volumes[vpath] = {
                            "device": message.path,
                            "raw_volume": None,
                            "available": False,
                            "seq": self._signal_seq,
                            "active": vrow.get("active", True),
                        }
            if any(k in delta for k in DEVICE_NOTED):
                self._signal_seq += 1
                self._device_seqs[message.path] = self._signal_seq
                self._emit_device_changed(message.path, self._signal_seq)
        elif message.member == "InterfacesRemoved":
            path, removed = message.body
            if MEDIA in removed:
                self.end_delay(path)
                prev_vol = self.volumes.get(path)
                dev_path = prev_vol["device"] if prev_vol else ""
                before = self._select_volume(dev_path) if dev_path else None
                self._signal_seq += 1
                seq = self._signal_seq
                # Always write a tombstone so in-flight snapshots cannot resurrect volume.
                self.volumes[path] = {
                    "device": dev_path,
                    "raw_volume": None,
                    "available": False,
                    "seq": seq,
                    "active": False,
                }
                if dev_path:
                    self._emit_volume_transition(dev_path, before, seq)
            if MEDIA_CONTROL in removed:
                self._signal_seq += 1
                self._media_control_seqs[path] = self._signal_seq
                self.media_controls.pop(path, None)
            if BATTERY in removed:
                prev_bat = self.batteries.get(path)
                self._signal_seq += 1
                # Store a tombstone so in-flight snapshots cannot resurrect stale battery.
                self.batteries[path] = {
                    "percentage": None,
                    "source": None,
                    "available": False,
                    "seq": self._signal_seq,
                }
                if prev_bat is not None and (
                    prev_bat["available"] or prev_bat["percentage"] is not None
                ):
                    ident = self._device_identity(path)
                    if ident:
                        aid, addr = ident
                        self._notify_device(
                            {
                                "type": "battery_changed",
                                "adapter_id": aid,
                                "address": addr,
                                "percentage": None,
                                "source": None,
                                "available": False,
                                "signal_seq": self._signal_seq,
                            }
                        )
            if DEVICE in removed:
                ident = self._device_identity(path)
                self.batteries.pop(path, None)
                self.media_controls.pop(path, None)
                for vpath in [
                    p for p, r in self.volumes.items() if r["device"] == path
                ]:
                    self.volumes.pop(vpath, None)
                self.devices.pop(path, None)
                if ident:
                    aid, addr = ident
                    self._signal_seq += 1
                    self._device_seqs[path] = self._signal_seq
                    self._media_control_seqs[path] = self._signal_seq
                    self._notify_device(
                        {
                            "type": "device_removed",
                            "adapter_id": aid,
                            "address": addr,
                            "signal_seq": self._signal_seq,
                        }
                    )
                else:
                    self._signal_seq += 1
                    self._media_control_seqs[path] = self._signal_seq
                self.tell("forgotten", device=ending(path))
        return None

    def update(
        self, path: str, delta: dict, invalid: list[str] | tuple[str, ...] = ()
    ) -> None:
        d = self.devices.setdefault(path, {})
        for key in invalid:
            d.pop(key, None)
        d.update(delta)
        if noted := {k: delta[k] for k in NOTED if k in delta}:
            self.tell("device", device=ending(path), **noted)
        adapter_path = d.get("Adapter", "")
        observe = self.observers.get(adapter_path)
        if not observe or not d.get("Address"):
            return
        include_all = bool(self.scan_include_all.get(adapter_path))
        if include_all:
            has_rssi = "RSSI" in delta
            has_meta = d.get("RSSI") is not None and any(
                k in delta for k in ("Name", "UUIDs", "Appearance", "Icon", "Class")
            )
            if not has_rssi and not has_meta:
                return
        elif "RSSI" not in delta or d.get("AddressType") == "random":
            return
        uuids = list(d.get("UUIDs", []))
        uuids_lower = {str(u).lower() for u in uuids}
        is_sink = SINK in uuids_lower
        device_class = d.get("Class")
        is_audio = type(device_class) is int and (device_class & 0x1F00) == 0x400
        if include_all:
            is_audio_device = _is_audio_hint(d, uuids_lower)
            is_hid = _is_hid_hint(d, uuids_lower)
            is_paired = bool(d.get("Paired"))
            if not (is_audio_device or is_hid or is_paired):
                return
            has_battery = path in self.batteries or BATTERY_SERVICE in uuids_lower
            observe(
                {
                    "address": d["Address"],
                    "name": d.get("Name"),
                    "sink": is_sink,
                    "audio": is_audio_device,
                    "hid": is_hid,
                    "uuids": uuids,
                    "battery": has_battery,
                    "paired": is_paired,
                    "rssi": delta.get("RSSI", d["RSSI"]),
                }
            )
            return
        if (
            not is_sink
            and not is_audio
            and (d.get("ServiceData") or d.get("ManufacturerData"))
        ):
            # Ignore pure BLE advertisements when observing Classic audio devices.
            return
        observe(
            {
                "address": d["Address"],
                "name": d.get("Name"),
                "sink": is_sink,
                "audio": is_audio,
                "rssi": delta["RSSI"],
            }
        )

    async def objects(self) -> dict:
        return (
            await self.call(
                "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"
            )
        )[0]

    async def adapters(self) -> list[dict]:
        await self.open()
        snap_seq = self._signal_seq
        objects = await self.objects()
        for path in list(self.delays):
            if MEDIA not in objects.get(path, {}):
                self.end_delay(path)
        for path, interfaces in objects.items():
            if MEDIA in interfaces:
                self.observe_delay(path, props(interfaces[MEDIA]), snapshot=True)
        merged_devices: dict[str, dict] = {}
        for p, o in objects.items():
            if DEVICE not in o:
                continue
            if self._device_seqs.get(p, 0) > snap_seq:
                if p in self.devices:
                    merged_devices[p] = self.devices[p]
            else:
                merged_devices[p] = props(o[DEVICE])
        for p, info in self.devices.items():
            if p not in merged_devices and self._device_seqs.get(p, 0) > snap_seq:
                merged_devices[p] = info
        self.devices = merged_devices
        merged_mc: dict[str, bool] = {}
        for p, o in objects.items():
            if MEDIA_CONTROL not in o:
                continue
            if self._media_control_seqs.get(p, 0) > snap_seq:
                if p in self.media_controls:
                    merged_mc[p] = self.media_controls[p]
            else:
                merged_mc[p] = bool(props(o[MEDIA_CONTROL]).get("Connected"))
        for p, connected in self.media_controls.items():
            if p not in merged_mc and self._media_control_seqs.get(p, 0) > snap_seq:
                merged_mc[p] = connected
        self.media_controls = merged_mc
        self.paths = {}
        self.adapter_addresses = {}
        self.adapter_gateway = {}
        self.listed = True
        result = []
        for path, o in objects.items():
            if ADAPTER not in o:
                continue
            d = props(o[ADAPTER])
            if not d.get("Address"):
                continue
            aid = "bt-" + hashlib.sha256(d["Address"].upper().encode()).hexdigest()[:24]
            self.paths[aid] = path
            self.adapter_addresses[aid] = d["Address"].upper()
            if "UUIDs" in d:
                adp_uuids = {str(u).lower() for u in d.get("UUIDs", [])}
                self.adapter_gateway[aid] = any(
                    u in adp_uuids for u in AUDIO_INPUT_GATEWAY_UUIDS
                )
            else:
                self.adapter_gateway[aid] = True
            classic = (
                "Roles" not in d
                or bool(d.get("Class"))
                or "central" not in d["Roles"]
                or any(u.startswith("000011") for u in d.get("UUIDs", []))
            )
            result.append(
                {
                    "adapter_id": aid,
                    "name": d.get("Name", "Bluetooth"),
                    "transport": transport(path),
                    "available": bool(d.get("Powered") and classic),
                    "capacity": 1,
                    "active_speaker_ids": [],
                    "error_code": "powered_off"
                    if not d.get("Powered")
                    else None
                    if classic
                    else "classic_unconfirmed",
                }
            )
        for path, interfaces in objects.items():
            if MEDIA in interfaces:
                self._record_volume(
                    path,
                    props(interfaces[MEDIA]),
                    from_snapshot=True,
                    snapshot_seq=snap_seq,
                )
            if BATTERY in interfaces:
                self._record_battery(
                    path,
                    props(interfaces[BATTERY]),
                    from_snapshot=True,
                    snapshot_seq=snap_seq,
                )
        affected_before: dict[str, tuple[str, dict] | None] = {}
        for path in list(self.volumes):
            if (
                MEDIA not in objects.get(path, {})
                and self.volumes[path]["seq"] <= snap_seq
            ):
                prev_vol = self.volumes[path]
                dev_path = prev_vol["device"]
                if dev_path and dev_path not in affected_before:
                    affected_before[dev_path] = self._select_volume(dev_path)
                self.volumes[path] = {
                    "device": dev_path,
                    "raw_volume": None,
                    "available": False,
                    "seq": snap_seq,
                    "active": False,
                }
        for dev_path, before in affected_before.items():
            self._emit_volume_transition(dev_path, before, snap_seq)
        for path in list(self.batteries):
            if (
                BATTERY not in objects.get(path, {})
                and self.batteries[path]["seq"] <= snap_seq
            ):
                prev_bat = self.batteries[path]
                self.batteries[path] = {
                    "percentage": None,
                    "source": None,
                    "available": False,
                    "seq": snap_seq,
                }
                if prev_bat["available"] or prev_bat["percentage"] is not None:
                    ident = self._device_identity(path)
                    if ident:
                        aid, addr = ident
                        self._notify_device(
                            {
                                "type": "battery_changed",
                                "adapter_id": aid,
                                "address": addr,
                                "percentage": None,
                                "source": None,
                                "available": False,
                                "signal_seq": snap_seq,
                            }
                        )
        return result

    async def bonded_devices(self) -> list[dict]:
        """All paired devices across known adapters with battery state."""
        await self.adapters()
        names = {path: adapter for adapter, path in self.paths.items()}
        items: list[dict] = []
        for path, d in self.devices.items():
            if (
                not d.get("Paired")
                or not d.get("Address")
                or d.get("Adapter") not in names
            ):
                continue
            uuids = list(d.get("UUIDs", []))
            bat = self.batteries.get(path)
            item = {
                "adapter_id": names[d["Adapter"]],
                "address": str(d["Address"]).upper(),
                "name": d.get("Name", ""),
                "connected": bool(d.get("Connected")),
                "uuids": uuids,
                "hid": _is_hid_hint(d, uuids),
                "battery_percentage": bat["percentage"] if bat else None,
                "battery_source": bat["source"] if bat else None,
                "battery_available": bool(bat and bat["available"]),
            }
            if meta := bluetooth_device_info(d):
                item["device_info"] = meta
            items.append(item)
        return items

    async def inspect_device(self, adapter_id: str, address: str) -> dict | None:
        """Read one device and its battery state without overwriting newer signals."""
        await self.open()
        path = self.paths.get(adapter_id)
        if not path:
            raise Fault("adapter_unavailable", 409)
        snap_seq = self._signal_seq
        objects = await self.objects()
        self.verify(adapter_id, objects.get(path, {}))
        target = address.upper()
        for remote, obj in objects.items():
            if DEVICE not in obj:
                continue
            d = props(obj[DEVICE])
            if d.get("Adapter") == path and str(d.get("Address", "")).upper() == target:
                if self._device_seqs.get(remote, 0) > snap_seq:
                    if remote not in self.devices:
                        return None
                    d = self.devices[remote]
                else:
                    self.devices[remote] = d
                if self._media_control_seqs.get(remote, 0) <= snap_seq:
                    if MEDIA_CONTROL in obj:
                        self.media_controls[remote] = bool(
                            props(obj[MEDIA_CONTROL]).get("Connected")
                        )
                    else:
                        self.media_controls.pop(remote, None)
                if BATTERY in obj:
                    self._record_battery(
                        remote,
                        props(obj[BATTERY]),
                        from_snapshot=True,
                        snapshot_seq=snap_seq,
                    )
                elif (
                    remote in self.batteries
                    and self.batteries[remote]["seq"] <= snap_seq
                ):
                    self.batteries[remote] = {
                        "percentage": None,
                        "source": None,
                        "available": False,
                        "seq": snap_seq,
                    }
                for mpath, mobj in objects.items():
                    if MEDIA in mobj:
                        mprops = props(mobj[MEDIA])
                        if mprops.get("Device") == remote:
                            self._record_volume(
                                mpath,
                                mprops,
                                from_snapshot=True,
                                snapshot_seq=snap_seq,
                            )
                for vpath, vrow in list(self.volumes.items()):
                    if (
                        vrow["device"] == remote
                        and MEDIA not in objects.get(vpath, {})
                        and vrow["seq"] <= snap_seq
                    ):
                        self.volumes[vpath] = {
                            "device": remote,
                            "raw_volume": None,
                            "available": False,
                            "seq": snap_seq,
                            "active": False,
                        }
                bat = self.batteries.get(remote)
                snapshot = {
                    "paired": bool(d.get("Paired")),
                    "connected": bool(d.get("Connected")),
                    "name": d.get("Name", ""),
                    "uuids": list(d.get("UUIDs", [])),
                    "battery_percentage": bat["percentage"] if bat else None,
                    "battery_source": bat["source"] if bat else None,
                    "battery_available": bool(bat and bat["available"]),
                    "signal_seq": bat["seq"] if bat else snap_seq,
                }
                if meta := bluetooth_device_info(d):
                    snapshot["device_info"] = meta
                return snapshot
        return None

    def adapter_address(self, adapter_id: str) -> str | None:
        """Return cached local adapter MAC for internal sysfs phys verification."""
        return self.adapter_addresses.get(adapter_id)

    def has_audio_gateway(self, adapter_id: str) -> bool:
        """True if local adapter supports HFP/HSP AG (or UUIDs omitted by BlueZ)."""
        return self.adapter_gateway.get(adapter_id, True)

    async def bonded(self) -> list[tuple[str, str, str, bool]]:
        """Paired speakers: adapter, address, name and whether one is connected."""
        await self.adapters()
        names = {path: adapter for adapter, path in self.paths.items()}
        return [
            (
                names[d["Adapter"]],
                d["Address"].upper(),
                d.get("Name", ""),
                bool(d.get("Connected")),
            )
            for d in self.devices.values()
            if d.get("Paired")
            and d.get("Address")
            and d.get("AddressType") != "random"
            and SINK in d.get("UUIDs", [])
            and d.get("Adapter") in names
        ]

    def linked(self, adapter: str, address: str) -> bool | None:
        """Whether BlueZ last reported this speaker connected. None before it did."""
        if not self.listed:
            return None
        path = self.paths.get(adapter)
        return path is not None and any(
            d.get("Adapter") == path and bool(d.get("Connected"))
            for d in self.devices.values()
            if d.get("Address", "").upper() == address.upper()
        )

    def outgoing(self, adapter: str, address: str) -> list[dict]:
        """Match the full BlueZ device and adapter, never the display suffix."""
        root = self.paths.get(adapter)
        rows: list[dict] = []
        if not root:
            return rows
        for path, device in self.delay_devices.items():
            info = self.devices.get(device, {})
            if (
                info.get("Adapter") == root
                and info.get("Connected")
                and info.get("Address", "").upper() == address.upper()
            ):
                rows.append(self.delays[path])
        return rows

    def quiet(self, adapter: str, address: str) -> bool:
        """No app of any user streams to this speaker. An unknown state is not quiet."""
        return all(r["state"] == "idle" for r in self.outgoing(adapter, address))

    def output_delay(self, adapter: str, address: str) -> dict | None:
        rows = self.outgoing(adapter, address)
        active = [row for row in rows if row["state"] == "active"]
        rows = active or rows
        if len(rows) != 1:
            return None
        return {k: rows[0][k] for k in ("reporting", "current_ms")}

    def verify(self, adapter: str, obj: dict) -> dict:
        """The path may belong to another adapter after one was unplugged."""
        d = props(obj.get(ADAPTER, {}))
        digest = hashlib.sha256(d.get("Address", "").upper().encode()).hexdigest()
        require(adapter == "bt-" + digest[:24], "adapter_unavailable", 409)
        return d

    async def power(self, adapter: str) -> None:
        """Turn on one adapter. BlueZ answers Busy while it is still starting."""
        path = self.paths[adapter]
        async with asyncio.timeout(5):
            while not self.verify(adapter, (await self.objects()).get(path, {})).get(
                "Powered"
            ):
                with suppress(Fault):
                    await self.call(
                        path,
                        "org.freedesktop.DBus.Properties",
                        "Set",
                        "ssv",
                        [ADAPTER, "Powered", Variant("b", True)],
                    )
                await asyncio.sleep(0.5)

    def _ensure_filter_sync(self, path: str) -> None:
        existing = self._filter_tasks.get(path)
        if existing is not None and not existing.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._sync_discovery_filter(path))
        self._filter_tasks[path] = task

        def _done(t: asyncio.Task[None]) -> None:
            if self._filter_tasks.get(path) is t:
                self._filter_tasks.pop(path, None)
            if not t.cancelled():
                with suppress(Exception):
                    t.exception()

        task.add_done_callback(_done)

    async def _sync_discovery_filter(self, path: str) -> None:
        while path in self.observers:
            desired = bool(self.scan_include_all.get(path))
            if self._applied_include_all.get(path) == desired:
                return
            try:
                await self.call(
                    path,
                    ADAPTER,
                    "SetDiscoveryFilter",
                    "a{sv}",
                    [_discovery_filter(desired)],
                )
            except (Fault, TimeoutError, OSError):
                return
            if path not in self.observers:
                return
            self._applied_include_all[path] = desired

    def set_scan_include_all(self, adapter: str, include_all: bool) -> None:
        if path := self.paths.get(adapter):
            desired = bool(include_all)
            self.scan_include_all[path] = desired
            if (
                path in self.observers
                and self._applied_include_all.get(path) != desired
            ):
                self._ensure_filter_sync(path)

    async def scan(
        self,
        adapter: str,
        observe: Callable[[dict], None],
        *,
        include_all: bool = False,
    ) -> None:
        path = self.paths[adapter]
        initial = bool(include_all)
        self.scan_include_all[path] = initial
        try:
            await self.call(
                path,
                ADAPTER,
                "SetDiscoveryFilter",
                "a{sv}",
                [_discovery_filter(initial)],
            )
        except BaseException:
            self.scan_include_all.pop(path, None)
            raise
        self._applied_include_all[path] = initial
        self.observers[path] = observe
        if bool(self.scan_include_all.get(path)) != initial:
            self._ensure_filter_sync(path)
        try:
            await self.call(path, ADAPTER, "StartDiscovery")
            await asyncio.Event().wait()
        finally:
            self.observers.pop(path, None)
            self.scan_include_all.pop(path, None)
            self._applied_include_all.pop(path, None)
            task = self._filter_tasks.pop(path, None)
            if task is not None and not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task
            await self.call(path, ADAPTER, "StopDiscovery")

    async def device(self, a: str, address: str) -> tuple[str, dict]:
        path = self.paths.get(a)
        if not path:
            raise Fault("adapter_unavailable", 409)
        objects = await self.objects()
        self.verify(a, objects.get(path, {}))
        for remote, obj in objects.items():
            if DEVICE in obj:
                d = props(obj[DEVICE])
                if d.get("Adapter") == path and d.get("Address", "").upper() == address:
                    return remote, d
        raise Fault("bond_missing")

    async def find(
        self, adapter: str, address: str, *, include_all: bool = False
    ) -> None:
        """Search until this device answers. Other devices are ignored."""
        seen = asyncio.Event()

        def observe(found: dict) -> None:
            if found["address"].upper() == address:
                seen.set()

        scan = asyncio.create_task(
            self.scan(adapter, observe, include_all=True)
            if include_all
            else self.scan(adapter, observe)
        )
        wait = asyncio.create_task(seen.wait())
        try:
            await asyncio.wait(
                (scan, wait), timeout=SEARCH, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            wait.cancel()
            scan.cancel()
            ended = scan.done()
            await asyncio.gather(scan, wait, return_exceptions=True)
        if ended:  # The search itself failed. Do not blame the speaker.
            raise Fault("adapter_unavailable")

    async def request(
        self,
        adapter: str,
        address: str,
        path: str,
        end: float,
        stop: asyncio.Event,
        *,
        can_remove: Callable[[], bool] | None = None,
    ) -> None:
        """Pair, or stop it when asked or at the limit and prove that BlueZ gave up.

        An unknown result would keep the adapter blocked until the next boot.
        """
        left = end - asyncio.get_running_loop().time()
        pair = asyncio.create_task(self.call(path, DEVICE, "Pair", limit=40))
        halt = asyncio.create_task(stop.wait())
        try:
            await asyncio.wait(
                (pair, halt), timeout=left, return_when=asyncio.FIRST_COMPLETED
            )
            if pair.done():
                await pair
                return
            with suppress(Fault, TimeoutError):
                await self.call(path, DEVICE, "CancelPairing", limit=1)
            await asyncio.wait((pair,), timeout=1)
            if pair.done():
                try:
                    await pair
                    return
                except Fault:
                    raise Fault("timeout") from None
            with suppress(Fault):
                await self.remove(adapter, address, can_remove=can_remove)
            try:
                await self.device(adapter, address)
            except Fault as exc:
                if exc.code == "bond_missing":
                    raise Fault("timeout") from None
                raise TimeoutError from exc
            raise TimeoutError
        finally:
            pair.cancel()
            halt.cancel()
            await asyncio.gather(pair, halt, return_exceptions=True)

    async def pair(self, adapter: str, address: str, valid: Callable[[], bool]) -> bool:
        clock = asyncio.get_running_loop().time
        end = clock() + LIMIT
        try:
            path, d = await self.device(adapter, address)
        except Fault as exc:
            if exc.code != "bond_missing":
                raise
            # BlueZ forgets an unpaired device about 30 seconds after a search ends.
            await self.find(adapter, address)
            path, d = await self.device(adapter, address)
        if d.get("Paired"):
            require(SINK in d.get("UUIDs", []), "unsupported_profile", 409)
            return False
        async with self.lock:
            if not self.agent:
                await self.call(
                    "/org/bluez",
                    BLUEZ + ".AgentManager1",
                    "RegisterAgent",
                    "os",
                    [AGENT, "NoInputNoOutput"],
                )
                self.agent = True
        require(valid(), "lease_expired", 409)
        self.allowed[path] = valid
        stop = asyncio.Event()

        async def start_pair() -> None:
            require(valid(), "lease_expired", 409)
            await self.request(adapter, address, path, end, stop)

        operation = asyncio.create_task(start_pair())
        try:
            try:
                await asyncio.shield(operation)
            except asyncio.CancelledError:
                self.allowed.pop(path, None)
                stop.set()
                try:
                    await settle(operation)
                except Fault:  # BlueZ ended it without a pairing.
                    raise asyncio.CancelledError from None
                await self.remove(adapter, address)
                raise
            try:
                _, d = await self.device(adapter, address)
                # Some speakers name their services only after pairing.
                late = clock() + 5
                while (
                    d.get("Paired")
                    and SINK not in d.get("UUIDs", [])
                    and not d.get("ServicesResolved")
                    and clock() < late
                ):
                    await asyncio.sleep(0.5)
                    _, d = await self.device(adapter, address)
                require(
                    d.get("Paired") and SINK in d.get("UUIDs", []),
                    "unsupported_profile",
                    409,
                )
                return True
            except BaseException:
                await self.remove(adapter, address)
                raise
        finally:
            self.allowed.pop(path, None)

    async def connect(
        self, adapter: str, address: str, valid: Callable[[], bool]
    ) -> None:
        path, d = await self.device(adapter, address)
        require(d.get("Paired"), "bond_missing", 409)
        require(SINK in d.get("UUIDs", []), "unsupported_profile", 409)
        require(valid(), "lease_expired", 409)

        async def start_connect() -> None:
            require(valid(), "lease_expired", 409)
            await self.call(path, DEVICE, "ConnectProfile", "s", [SINK])

        operation = asyncio.create_task(start_connect())
        try:
            await asyncio.shield(operation)
        except asyncio.CancelledError:
            # Cancellation of a Python waiter is not a BlueZ completion signal.
            await settle(operation)
            raise

    async def disconnect(self, adapter: str, address: str) -> bool:
        key = (adapter, address.upper())
        self.last_shared_profile_released.discard(key)
        try:
            path, d = await self.device(adapter, address)
            profile_released = False
            if d.get("Connected"):
                try:
                    await self.call(path, DEVICE, "DisconnectProfile", "s", [SINK])
                    profile_released = True
                except Fault as exc:
                    if exc.code == "adapter_unavailable":
                        raise
                path, d = await self.device(adapter, address)
            if d.get("Connected"):
                # Never drop the whole link when a BLE proxy or device session shares it.
                if self.shared and self.shared(adapter, address):
                    if profile_released:
                        self.last_shared_profile_released.add(key)
                    return False
                await self.call(path, DEVICE, "Disconnect")
                _, d = await self.device(adapter, address)
            return d.get("Connected") is False
        except Fault as exc:
            return exc.code == "bond_missing"

    async def remove(
        self,
        adapter: str,
        address: str,
        *,
        can_remove: Callable[[], bool] | None = None,
    ) -> None:
        adapter_path = self.paths.get(adapter)
        if not adapter_path:
            raise Fault("adapter_unavailable", 409)
        path, _ = await self.device(adapter, address)
        if can_remove is not None:
            require(can_remove(), "shared_device", 409)
        elif self.bond_shared and self.bond_shared(adapter, address):
            raise Fault("shared_device", 409)
        await self.call(adapter_path, ADAPTER, "RemoveDevice", "o", [path])

    async def _pair_with_pin_agent(
        self,
        adapter_id: str,
        address: str,
        path: str,
        end: float,
        valid: Callable[[], bool],
        can_remove: Callable[[], bool] | None,
        on_pin: Callable[[str, int | None], None],
    ) -> bool:
        """Run a scoped DisplayOnly Agent1 on a temporary D-Bus connection.

        Returns True if this call created a new bond, False if AlreadyExists.
        """
        owner_before = self.owner
        if not owner_before:
            raise Fault("adapter_unavailable", 409)
        pin_bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        registered = False

        def handle_pin(message: Message) -> Message | None:
            if (
                not self.owner
                or message.sender != owner_before
                or self.owner != owner_before
            ):
                return None
            if (
                message.message_type != MessageType.METHOD_CALL
                or message.path != PIN_AGENT
                or message.interface != BLUEZ + ".Agent1"
            ):
                return None
            if message.member in ("Cancel", "Release"):
                return Message.new_method_return(message)
            if message.body and message.body[0] == path and valid():
                if message.member == "DisplayPasskey" and len(message.body) >= 3:
                    raw_pk, raw_ent = message.body[1], message.body[2]
                    if (
                        type(raw_pk) is int
                        and 0 <= raw_pk <= 999999
                        and type(raw_ent) is int
                        and 0 <= raw_ent <= 6
                    ):
                        on_pin(f"{raw_pk:06d}", raw_ent)
                        return Message.new_method_return(message)
                    return Message.new_error(
                        message,
                        "org.bluez.Error.Rejected",
                        "Invalid passkey payload.",
                    )
                if message.member == "DisplayPinCode" and len(message.body) >= 2:
                    raw_pin = message.body[1]
                    if (
                        isinstance(raw_pin, str)
                        and 0 < len(raw_pin) <= 16
                        and raw_pin.isascii()
                    ):
                        on_pin(raw_pin, None)
                        return Message.new_method_return(message)
                    return Message.new_error(
                        message,
                        "org.bluez.Error.Rejected",
                        "Invalid PIN code payload.",
                    )
                if message.member in ("RequestAuthorization", "AuthorizeService"):
                    return Message.new_method_return(message)
            return Message.new_error(
                message,
                "org.bluez.Error.Rejected",
                "Only the approved device pairing is permitted.",
            )

        pin_bus.add_message_handler(handle_pin)
        pair_task: asyncio.Task[bool] | None = None
        try:
            reg_reply = await asyncio.wait_for(
                pin_bus.call(
                    Message(
                        destination=owner_before,
                        path="/org/bluez",
                        interface=BLUEZ + ".AgentManager1",
                        member="RegisterAgent",
                        signature="os",
                        body=[PIN_AGENT, "DisplayOnly"],
                    )
                ),
                timeout=5,
            )
            if (
                reg_reply is None
                or reg_reply.message_type != MessageType.METHOD_RETURN
                or self.owner != owner_before
            ):
                raise Fault("pairing_rejected", 409)
            registered = True
            require(valid(), "cancelled", 409)
            rem = end - asyncio.get_running_loop().time()
            require(rem > 0, "timeout", 409)

            async def call_pair() -> bool:
                reply = await pin_bus.call(
                    Message(
                        destination=owner_before,
                        path=path,
                        interface=DEVICE,
                        member="Pair",
                    )
                )
                if reply is None or self.owner != owner_before:
                    raise Fault("adapter_unavailable", 409)
                if reply.message_type != MessageType.METHOD_RETURN:
                    err = (reply.error_name or "").rsplit(".", 1)[-1]
                    if err == "AlreadyExists":
                        return False
                    raise Fault("pairing_rejected", 409)
                return True

            async def stop_pair_cleanly() -> None:
                with suppress(Exception):
                    await asyncio.wait_for(
                        pin_bus.call(
                            Message(
                                destination=owner_before,
                                path=path,
                                interface=DEVICE,
                                member="CancelPairing",
                            )
                        ),
                        timeout=1,
                    )

            pair_task = asyncio.create_task(call_pair())
            try:
                done, _ = await asyncio.wait((pair_task,), timeout=rem)
            except asyncio.CancelledError:
                await stop_pair_cleanly()
                await asyncio.wait((pair_task,), timeout=1)
                if pair_task.done():
                    try:
                        created = await pair_task
                    except Fault:
                        raise asyncio.CancelledError from None
                    if created:
                        with suppress(Fault):
                            await self.remove(
                                adapter_id, address, can_remove=can_remove
                            )
                    raise
                # BlueZ did not settle within 1s after CancelPairing.
                try:
                    _, info = await self.device(adapter_id, address)
                except Fault as exc:
                    if exc.code == "bond_missing":
                        raise asyncio.CancelledError from None
                    raise TimeoutError from None
                if not info.get("Paired"):
                    raise asyncio.CancelledError from None
                raise TimeoutError from None
            if pair_task in done:
                return await pair_task
            # Deadline reached: ask BlueZ to cancel and verify cleanly before escalating.
            await stop_pair_cleanly()
            await asyncio.wait((pair_task,), timeout=1)
            if pair_task.done():
                try:
                    return await pair_task
                except Fault:
                    raise Fault("timeout", 409) from None
            try:
                _, info = await self.device(adapter_id, address)
            except Fault as exc:
                if exc.code == "bond_missing":
                    raise Fault("timeout", 409) from None
                raise TimeoutError from None
            if not info.get("Paired"):
                raise Fault("timeout", 409)
            raise TimeoutError
        finally:
            if pair_task is not None and not pair_task.done():
                pair_task.cancel()
                await asyncio.gather(pair_task, return_exceptions=True)
            if registered and self.owner == owner_before:
                with suppress(Exception):
                    await asyncio.wait_for(
                        pin_bus.call(
                            Message(
                                destination=owner_before,
                                path="/org/bluez",
                                interface=BLUEZ + ".AgentManager1",
                                member="UnregisterAgent",
                                signature="o",
                                body=[PIN_AGENT],
                            )
                        ),
                        timeout=3,
                    )
            with suppress(Exception):
                pin_bus.disconnect()

    async def pair_device(
        self,
        adapter_id: str,
        address: str,
        valid: Callable[[], bool],
        *,
        can_remove: Callable[[], bool] | None = None,
        on_pin: Callable[[str, int | None], None] | None = None,
    ) -> bool:
        """Pair a general Bluetooth device using scoped Just Works or DisplayOnly PIN agent."""
        target = address.upper()
        clock = asyncio.get_running_loop().time
        end = clock() + LIMIT
        try:
            path, d = await self.device(adapter_id, target)
        except Fault as exc:
            if exc.code != "bond_missing":
                raise
            await self.find(adapter_id, target, include_all=True)
            path, d = await self.device(adapter_id, target)
        if d.get("Paired"):
            return False
        if on_pin is not None:
            require(valid(), "cancelled", 409)
            created = await self._pair_with_pin_agent(
                adapter_id, target, path, end, valid, can_remove, on_pin
            )
            try:
                _, d = await self.device(adapter_id, target)
                require(bool(d.get("Paired")), "pairing_rejected", 409)
                return created
            except BaseException:
                if created:
                    with suppress(Fault):
                        await self.remove(adapter_id, target, can_remove=can_remove)
                raise
        async with self.lock:
            if not self.agent:
                await self.call(
                    "/org/bluez",
                    BLUEZ + ".AgentManager1",
                    "RegisterAgent",
                    "os",
                    [AGENT, "NoInputNoOutput"],
                )
                self.agent = True
        require(valid(), "cancelled", 409)
        self.device_allowed[path] = valid
        stop = asyncio.Event()

        async def start_pair() -> None:
            require(valid(), "cancelled", 409)
            await self.request(
                adapter_id, target, path, end, stop, can_remove=can_remove
            )

        operation = asyncio.create_task(start_pair())
        try:
            try:
                await asyncio.shield(operation)
            except asyncio.CancelledError:
                self.device_allowed.pop(path, None)
                stop.set()
                try:
                    await settle(operation)
                except Fault:
                    raise asyncio.CancelledError from None
                await self.remove(adapter_id, target, can_remove=can_remove)
                raise
            try:
                _, d = await self.device(adapter_id, target)
                require(bool(d.get("Paired")), "pairing_rejected", 409)
                return True
            except BaseException:
                await self.remove(adapter_id, target, can_remove=can_remove)
                raise
        finally:
            self.device_allowed.pop(path, None)

    async def connect_device(
        self, adapter_id: str, address: str, valid: Callable[[], bool]
    ) -> None:
        """Connect a paired general Bluetooth device via Device1.Connect."""
        target = address.upper()
        path, d = await self.device(adapter_id, target)
        require(d.get("Paired"), "bond_missing", 409)
        require(valid(), "cancelled", 409)

        async def start_connect() -> None:
            require(valid(), "cancelled", 409)
            await self.call(path, DEVICE, "Connect")

        operation = asyncio.create_task(start_connect())
        try:
            await asyncio.shield(operation)
        except asyncio.CancelledError:
            await settle(operation)
            raise

    async def disconnect_device(
        self,
        adapter_id: str,
        address: str,
        *,
        can_disconnect_link: Callable[[], bool],
    ) -> bool:
        """Disconnect whole link only if shared ownership check allows right before D-Bus call."""
        target = address.upper()
        try:
            path, d = await self.device(adapter_id, target)
            if d.get("Connected"):
                if not can_disconnect_link():
                    return False
                await self.call(path, DEVICE, "Disconnect")
                _, d = await self.device(adapter_id, target)
            return d.get("Connected") is False
        except Fault as exc:
            return exc.code == "bond_missing"

    async def remove_device(
        self,
        adapter_id: str,
        address: str,
        *,
        can_remove: Callable[[], bool],
    ) -> None:
        """Remove OS bond only if shared ownership check allows right before RemoveDevice."""
        target = address.upper()
        adapter_path = self.paths.get(adapter_id)
        if not adapter_path:
            raise Fault("adapter_unavailable", 409)
        path, _ = await self.device(adapter_id, target)
        require(can_remove(), "shared_device", 409)
        await self.call(adapter_path, ADAPTER, "RemoveDevice", "o", [path])

    async def register_avrcp_player(self, adapter_id: str) -> bool:
        """Register Bluadio's MPRIS player on adapter Media1 if supported."""
        await self.open()
        adapter_path = self.paths.get(adapter_id)
        if not adapter_path:
            raise Fault("adapter_unavailable", 409)
        if adapter_path in self.avrcp_adapters:
            return True
        if not self.bus or not self.bus.connected:
            raise Fault("adapter_unavailable", 409)
        owner_before = self.owner
        mpris_path = _mpris_path(adapter_path)
        # Map path and mark uncertain before awaiting so BlueZ can read properties during registration
        # and cancellation/timeout still attempts cleanup.
        self.avrcp_paths[mpris_path] = adapter_path
        self.avrcp_uncertain.add(adapter_path)
        msg = Message(
            destination=owner_before or BLUEZ,
            path=adapter_path,
            interface=MEDIA_IFACE,
            member="RegisterPlayer",
            signature="oa{sv}",
            body=[mpris_path, self._mpris_props(adapter_path)],
        )
        async with asyncio.timeout(5):
            reply = await self.bus.call(msg)
        if not reply:
            raise TimeoutError
        if self.owner != owner_before:
            # BlueZ restarted while in flight; do not mark registered on the new owner.
            return False
        if reply.message_type != MessageType.METHOD_RETURN:
            if reply.error_name in (
                "org.freedesktop.DBus.Error.UnknownInterface",
                "org.freedesktop.DBus.Error.UnknownMethod",
                "org.bluez.Error.NotSupported",
            ):
                self.avrcp_uncertain.discard(adapter_path)
                if adapter_path not in self.avrcp_adapters:
                    self.avrcp_paths.pop(mpris_path, None)
                return False
            if reply.error_name == "org.bluez.Error.AlreadyExists":
                self.avrcp_uncertain.discard(adapter_path)
                self.avrcp_adapters.add(adapter_path)
                return True
            self.avrcp_uncertain.discard(adapter_path)
            if adapter_path not in self.avrcp_adapters:
                self.avrcp_paths.pop(mpris_path, None)
            raise Fault("avrcp_unavailable", 409)
        self.avrcp_uncertain.discard(adapter_path)
        self.avrcp_adapters.add(adapter_path)
        return True

    async def unregister_avrcp_player(self, adapter_id: str) -> None:
        """Unregister Bluadio's MPRIS player when no device uses AVRCP on adapter."""
        adapter_path = self.paths.get(adapter_id)
        if not adapter_path or (
            adapter_path not in self.avrcp_adapters
            and adapter_path not in self.avrcp_uncertain
        ):
            return
        if not self.bus or not self.bus.connected:
            return
        mpris_path = _mpris_path(adapter_path)
        msg = Message(
            destination=self.owner or BLUEZ,
            path=adapter_path,
            interface=MEDIA_IFACE,
            member="UnregisterPlayer",
            signature="o",
            body=[mpris_path],
        )
        try:
            async with asyncio.timeout(5):
                reply = await self.bus.call(msg)
        except TimeoutError:
            # Keep uncertain so a later cleanup can retry.
            self.avrcp_adapters.discard(adapter_path)
            self.avrcp_uncertain.add(adapter_path)
            return
        if reply and (
            reply.message_type == MessageType.METHOD_RETURN
            or reply.error_name
            in (
                "org.bluez.Error.DoesNotExist",
                "org.bluez.Error.InvalidArguments",
                "org.freedesktop.DBus.Error.UnknownObject",
                "org.freedesktop.DBus.Error.UnknownInterface",
                "org.freedesktop.DBus.Error.UnknownMethod",
            )
        ):
            self.avrcp_adapters.discard(adapter_path)
            self.avrcp_uncertain.discard(adapter_path)
            self.avrcp_paths.pop(mpris_path, None)
            self.avrcp_status.pop(adapter_path, None)
        else:
            self.avrcp_adapters.discard(adapter_path)
            self.avrcp_uncertain.add(adapter_path)

    async def close(self) -> None:
        tasks = list(self._filter_tasks.values())
        self._filter_tasks.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self.bus:
            self.bus.disconnect()
