"""Linux evdev verification and non-exclusive reader for Bluetooth HID devices.

Only Classic HID and BLE HOGP nodes (BUS_BLUETOOTH = 0x05) whose sysfs `uniq`
and `phys` match an explicitly approved (adapter_address, device_address) pair
are opened. USB, built-in, and unknown nodes are always rejected. Nodes are
never grabbed exclusively (no EVIOCGRAB) and global `input` group membership is
never required or recommended.
"""

import asyncio
import contextlib
import errno
import fcntl
import os
import re
import stat
import struct
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

INPUT_EVENT_FORMAT = "@llHHi"
INPUT_EVENT_SIZE = struct.calcsize(INPUT_EVENT_FORMAT)

EV_SYN = 0x00
EV_KEY = 0x01
EV_REL = 0x02
EV_ABS = 0x03

BUS_BLUETOOTH = 0x05

POINTER_REL_CODES = frozenset({0, 1})  # REL_X, REL_Y
SCROLL_REL_CODE = 8  # REL_WHEEL

# Linux input-event-codes.h key/button names mapped to canonical controls.
KEY_NAMES: dict[int, str] = {
    # Common keyboard keys
    1: "key_esc",
    14: "key_backspace",
    15: "key_tab",
    16: "key_q",
    17: "key_w",
    18: "key_e",
    19: "key_r",
    20: "key_t",
    21: "key_y",
    22: "key_u",
    23: "key_i",
    24: "key_o",
    25: "key_p",
    28: "key_enter",
    30: "key_a",
    31: "key_s",
    32: "key_d",
    33: "key_f",
    34: "key_g",
    35: "key_h",
    36: "key_j",
    37: "key_k",
    38: "key_l",
    44: "key_z",
    45: "key_x",
    46: "key_c",
    47: "key_v",
    48: "key_b",
    49: "key_n",
    50: "key_m",
    57: "key_space",
    59: "key_f1",
    60: "key_f2",
    61: "key_f3",
    62: "key_f4",
    63: "key_f5",
    64: "key_f6",
    65: "key_f7",
    66: "key_f8",
    67: "key_f9",
    68: "key_f10",
    87: "key_f11",
    88: "key_f12",
    102: "key_home",
    103: "key_up",
    104: "key_pageup",
    105: "key_left",
    106: "key_right",
    107: "key_end",
    108: "key_down",
    109: "key_pagedown",
    111: "key_delete",
    # Media & volume controls
    113: "key_mute",
    114: "key_volumedown",
    115: "key_volumeup",
    119: "key_pause",
    128: "key_stop",
    163: "key_nextsong",
    164: "key_playpause",
    165: "key_previoussong",
    166: "key_stopcd",
    200: "key_playcd",
    201: "key_pausecd",
    207: "key_play",
    # Mouse buttons
    272: "btn_left",
    273: "btn_right",
    274: "btn_middle",
    275: "btn_side",
    276: "btn_extra",
    # Gamepad buttons
    304: "btn_south",
    305: "btn_east",
    307: "btn_north",
    308: "btn_west",
    310: "btn_tl",
    311: "btn_tr",
    314: "btn_select",
    315: "btn_start",
    316: "btn_mode",
    317: "btn_thumbl",
    318: "btn_thumbr",
    544: "btn_dpad_up",
    545: "btn_dpad_down",
    546: "btn_dpad_left",
    547: "btn_dpad_right",
}

KEY_CONTROL_NAMES = frozenset(KEY_NAMES.values())

MEDIA_HID_CONTROLS = frozenset(
    {
        "key_playpause",
        "key_play",
        "key_playcd",
        "key_pause",
        "key_pausecd",
        "key_stop",
        "key_stopcd",
        "key_nextsong",
        "key_previoussong",
    }
)

GAMEPAD_ABS_NAMES: dict[int, str] = {
    0: "abs_x",
    1: "abs_y",
    2: "abs_z",
    3: "abs_rx",
    4: "abs_ry",
    5: "abs_rz",
    16: "abs_hat0x",
    17: "abs_hat0y",
}

_GAMEPAD_BTN_CODES = frozenset(
    {304, 305, 307, 308, 310, 311, 314, 315, 316, 317, 318, 544, 545, 546, 547}
)
_MOUSE_BTN_CODES = frozenset({272, 273, 274, 275, 276})
_TOUCH_BTN_CODES = frozenset(
    {0x140, 0x141, 0x142, 0x143, 0x144, 0x145, 0x14A, 0x14D, 0x14E, 0x14F}
)
_MT_POSITION_CODES = frozenset({0x35, 0x36})
_KBD_HINT_CODES = frozenset({1, 28, 30, 57, 103, 105, 106, 108})

_EVENT_NAME_RE = re.compile(r"^event(\d+)$")
_MAC_EXACT_RE = re.compile(r"^([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})$")
_MAC_PREFIX_RE = re.compile(r"^([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})(?:/.*)?$")

_IOC_NRBITS = 8
_IOC_TYPEBITS = 8
_IOC_SIZEBITS = 14
_IOC_NRSHIFT = 0
_IOC_TYPESHIFT = _IOC_NRSHIFT + _IOC_NRBITS
_IOC_SIZESHIFT = _IOC_TYPESHIFT + _IOC_TYPEBITS
_IOC_DIRSHIFT = _IOC_SIZESHIFT + _IOC_SIZEBITS
_IOC_READ = 2
_ABSINFO_FORMAT = "iiiiii"
_ABSINFO_SIZE = struct.calcsize(_ABSINFO_FORMAT)


def _eviocgabs(code: int) -> int:
    return (
        (_IOC_READ << _IOC_DIRSHIFT)
        | (ord("E") << _IOC_TYPESHIFT)
        | ((0x40 + code) << _IOC_NRSHIFT)
        | (_ABSINFO_SIZE << _IOC_SIZESHIFT)
    )


def hid_permission_recovery(event_node: str | None = None) -> str:
    """Least-privilege permission setup and revocation guidance without input group."""
    node = event_node or "/dev/input/eventN"
    return (
        f"Grant per-device read access without adding the user to the global input group: "
        f'sudo setfacl -m u:$USER:r "{node}" (recommended for headless systemd user services; '
        "for active local logind seats you can also use a udev rule with "
        'SUBSYSTEM=="input", KERNEL=="event*", ATTRS{uniq}=="<device>", TAG+="uaccess" '
        "and run sudo udevadm control --reload-rules && sudo udevadm trigger). "
        f'To revoke: sudo setfacl -x u:$USER "{node}" (or remove the udev rule and re-trigger).'
    )


def _parse_mac(raw: str, *, allow_prefix: bool) -> str | None:
    text = raw.strip()
    if not text:
        return None
    pattern = _MAC_PREFIX_RE if allow_prefix else _MAC_EXACT_RE
    match = pattern.match(text)
    if not match:
        return None
    return match.group(1).upper()


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return None


def _read_sysfs_cap_bits(path: Path) -> set[int]:
    raw = _read_text(path)
    if not raw:
        return set()
    words = raw.split()
    bits: set[int] = set()
    word_bits = 64 if struct.calcsize("L") == 8 else 32
    for idx, word in enumerate(reversed(words)):
        try:
            val = int(word, 16)
        except ValueError:
            return set()
        bit = 0
        while val:
            if val & 1:
                bits.add(idx * word_bits + bit)
            val >>= 1
            bit += 1
    return bits


def _classify_subtype(device_dir: Path) -> str:
    caps = device_dir / "capabilities"
    ev_bits = _read_sysfs_cap_bits(caps / "ev")
    key_bits = _read_sysfs_cap_bits(caps / "key")
    rel_bits = _read_sysfs_cap_bits(caps / "rel")
    abs_bits = _read_sysfs_cap_bits(caps / "abs")
    # Touch and pointer devices can expose ABS_X/Y, sometimes alongside buttons.
    if (
        (key_bits & (_TOUCH_BTN_CODES | _MOUSE_BTN_CODES))
        or (abs_bits & _MT_POSITION_CODES)
        or (EV_REL in ev_bits and rel_bits & {0, 1, SCROLL_REL_CODE})
    ):
        return "mouse"
    if key_bits & _GAMEPAD_BTN_CODES:
        return "gamepad"
    if (key_bits & _KBD_HINT_CODES) or len(key_bits) >= 20:
        return "keyboard"
    return "remote"


@dataclass(frozen=True)
class VerifiedHidNode:
    event_path: Path
    device_id: str
    adapter_id: str
    adapter_address: str
    device_address: str
    subtype: str
    rdev: int
    ino: int
    abs_ranges: dict[int, tuple[int, int]] = field(default_factory=dict)


def verify_evdev_node(
    event_path: Path,
    sysfs_root: Path,
    approved_pairs: dict[tuple[str, str], tuple[str, str]],
    *,
    allow_non_char: bool = False,
) -> VerifiedHidNode | None:
    """Verify that an evdev node belongs to an approved Bluetooth HID device.

    Returns ``None`` for USB, built-in, virtual, unapproved, symlinked, or
    unverifiable nodes.
    """
    if not _EVENT_NAME_RE.match(event_path.name):
        return None
    try:
        st = event_path.lstat()
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode):
        return None
    if not allow_non_char and not stat.S_ISCHR(st.st_mode):
        return None

    device_dir = sysfs_root / event_path.name / "device"
    bustype_raw = _read_text(device_dir / "id" / "bustype")
    if bustype_raw is None:
        return None
    try:
        bustype = int(bustype_raw, 16)
    except ValueError:
        return None
    if bustype != BUS_BLUETOOTH:
        return None

    uniq_raw = _read_text(device_dir / "uniq")
    phys_raw = _read_text(device_dir / "phys")
    if uniq_raw is None or phys_raw is None:
        return None
    dev_mac = _parse_mac(uniq_raw, allow_prefix=False)
    adp_mac = _parse_mac(phys_raw, allow_prefix=True)
    if dev_mac is None or adp_mac is None:
        return None

    owner = approved_pairs.get((adp_mac, dev_mac))
    if owner is None:
        return None
    device_id, adapter_id = owner
    subtype = _classify_subtype(device_dir)
    return VerifiedHidNode(
        event_path=event_path,
        device_id=device_id,
        adapter_id=adapter_id,
        adapter_address=adp_mac,
        device_address=dev_mac,
        subtype=subtype,
        rdev=st.st_rdev,
        ino=st.st_ino,
    )


def _read_abs_ranges(fd: int) -> dict[int, tuple[int, int]]:
    ranges: dict[int, tuple[int, int]] = {}
    for code in GAMEPAD_ABS_NAMES:
        buf = bytearray(_ABSINFO_SIZE)
        try:
            fcntl.ioctl(fd, _eviocgabs(code), buf, True)
        except OSError:
            continue
        _val, minimum, maximum, _fuzz, _flat, _res = struct.unpack(_ABSINFO_FORMAT, buf)
        if maximum > minimum:
            ranges[code] = (minimum, maximum)
    return ranges


def decode_input_events(buffer: bytes) -> tuple[list[tuple[int, int, int]], bytes]:
    """Decode complete Linux ``input_event`` records from ``buffer``."""
    count = len(buffer) // INPUT_EVENT_SIZE
    events: list[tuple[int, int, int]] = []
    for i in range(count):
        offset = i * INPUT_EVENT_SIZE
        _sec, _usec, ev_type, code, value = struct.unpack_from(
            INPUT_EVENT_FORMAT, buffer, offset
        )
        events.append((ev_type, code, value))
    return events, buffer[count * INPUT_EVENT_SIZE :]


@dataclass
class _OpenNode:
    verified: VerifiedHidNode
    fd: int
    buffer: bytes = b""
    reader_attached: bool = False


class LinuxHidEvdevBackend:
    """Watches Linux ``/dev/input/event*`` nodes for approved Bluetooth HID devices."""

    def __init__(
        self,
        *,
        dev_root: Path = Path("/dev/input"),
        sysfs_root: Path = Path("/sys/class/input"),
        allow_non_char: bool = False,
    ) -> None:
        self.dev_root = dev_root
        self.sysfs_root = sysfs_root
        self.allow_non_char = allow_non_char
        self._observer: Callable[[dict], None] | None = None
        self._approved_pairs: dict[tuple[str, str], tuple[str, str]] = {}
        self._approved_ids: set[str] = set()
        self._motion_ids: set[str] = set()
        self._nodes: dict[str, _OpenNode] = {}
        self._denied: dict[str, tuple[str, str]] = {}  # event_path -> (device_id, node)
        self._device_subtypes: dict[str, str] = {}
        self._last_status: dict[str, dict] = {}
        self._closed = False

    def set_observer(self, callback: Callable[[dict], None] | None) -> None:
        self._observer = callback

    def sync_approved(self, devices: list[dict]) -> None:
        """Update approved Bluetooth HID devices and reconcile open evdev nodes."""
        pairs: dict[tuple[str, str], tuple[str, str]] = {}
        ids: set[str] = set()
        for dev in devices:
            if not dev.get("enabled"):
                continue
            did = dev.get("device_id")
            aid = dev.get("adapter_id")
            adp_addr = dev.get("adapter_address")
            dev_addr = dev.get("address")
            if (
                isinstance(did, str)
                and isinstance(aid, str)
                and isinstance(adp_addr, str)
                and isinstance(dev_addr, str)
            ):
                adp_mac = _parse_mac(adp_addr, allow_prefix=False)
                dev_mac = _parse_mac(dev_addr, allow_prefix=False)
                if adp_mac and dev_mac:
                    pairs[(adp_mac, dev_mac)] = (did, aid)
                    ids.add(did)
        self._approved_pairs = pairs
        self._motion_ids = {
            dev["device_id"]
            for dev in devices
            if dev.get("device_id") in ids and dev.get("motion") is True
        }
        self._approved_ids = ids
        if not self._closed:
            self.rescan()

    def status(self, device_id: str) -> dict:
        open_nodes = [
            n for n in self._nodes.values() if n.verified.device_id == device_id
        ]
        denied_nodes = [node for did, node in self._denied.values() if did == device_id]
        if open_nodes:
            subtype = open_nodes[0].verified.subtype
            if denied_nodes:
                return {
                    "state": "connected",
                    "subtype": subtype,
                    "permission_state": "permission_denied",
                    "recovery": hid_permission_recovery(denied_nodes[0]),
                }
            return {
                "state": "connected",
                "subtype": subtype,
                "permission_state": "ok",
                "recovery": None,
            }
        if denied_nodes:
            return {
                "state": "permission_denied",
                "subtype": self._device_subtypes.get(device_id),
                "permission_state": "permission_denied",
                "recovery": hid_permission_recovery(denied_nodes[0]),
            }
        return {
            "state": "unavailable",
            "subtype": self._device_subtypes.get(device_id),
            "permission_state": "ok",
            "recovery": None,
        }

    def _emit_status_changes(self) -> None:
        cb = self._observer
        if cb is None:
            return
        tracked = set(self._last_status) | self._approved_ids
        for did in sorted(tracked):
            cur = self.status(did)
            if did not in self._approved_ids:
                self._last_status.pop(did, None)
                continue
            if self._last_status.get(did) != cur:
                self._last_status[did] = cur
                cb({"type": "hid_status", "device_id": did, **cur})

    def _close_node(self, key: str) -> None:
        node = self._nodes.pop(key, None)
        if node is None:
            return
        if node.reader_attached:
            with contextlib.suppress(RuntimeError, ValueError):
                asyncio.get_running_loop().remove_reader(node.fd)
        with contextlib.suppress(OSError):
            os.close(node.fd)
        # Report the gap even if the same scan immediately opens a replacement.
        self._emit_status_changes()

    def _open_verified(self, verified: VerifiedHidNode) -> None:
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(verified.event_path, flags)
        except PermissionError:
            self._denied[str(verified.event_path)] = (
                verified.device_id,
                str(verified.event_path),
            )
            self._device_subtypes[verified.device_id] = verified.subtype
            return
        except OSError:
            return
        try:
            fst = os.fstat(fd)
            if fst.st_rdev != verified.rdev or fst.st_ino != verified.ino:
                os.close(fd)
                return
            if not self.allow_non_char and not stat.S_ISCHR(fst.st_mode):
                os.close(fd)
                return
            abs_ranges = _read_abs_ranges(fd) if stat.S_ISCHR(fst.st_mode) else {}
        except OSError:
            with contextlib.suppress(OSError):
                os.close(fd)
            return
        updated = VerifiedHidNode(
            event_path=verified.event_path,
            device_id=verified.device_id,
            adapter_id=verified.adapter_id,
            adapter_address=verified.adapter_address,
            device_address=verified.device_address,
            subtype=verified.subtype,
            rdev=verified.rdev,
            ino=verified.ino,
            abs_ranges=abs_ranges,
        )
        node = _OpenNode(verified=updated, fd=fd)
        key = str(verified.event_path)
        self._denied.pop(key, None)
        self._device_subtypes[verified.device_id] = verified.subtype
        self._nodes[key] = node
        try:
            loop = asyncio.get_running_loop()
            loop.add_reader(fd, self._on_readable, key)
            node.reader_attached = True
        except (RuntimeError, PermissionError, OSError):
            # Fallback if no running loop or fd does not support epoll.
            node.reader_attached = False

    def _on_readable(self, key: str) -> None:
        self.read_now(key)

    def read_now(self, key: str) -> int:
        """Read available input events from an open node; returns event count."""
        node = self._nodes.get(key)
        if node is None:
            return 0
        # Re-verify identity BEFORE reading so reused nodes never leak events.
        current = verify_evdev_node(
            node.verified.event_path,
            self.sysfs_root,
            self._approved_pairs,
            allow_non_char=self.allow_non_char,
        )
        if (
            current is None
            or current.device_id != node.verified.device_id
            or current.rdev != node.verified.rdev
            or current.ino != node.verified.ino
        ):
            self._close_node(key)
            if current is not None:
                self._open_verified(current)
            self._emit_status_changes()
            return 0
        try:
            chunk = os.read(node.fd, 4096)
        except BlockingIOError:
            return 0
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                return 0
            # Node disappeared or changed: close and re-verify on next scan.
            self._close_node(key)
            self._emit_status_changes()
            return 0
        if not chunk:
            self._close_node(key)
            self._emit_status_changes()
            return 0
        events, rest = decode_input_events(node.buffer + chunk)
        node.buffer = rest
        cb = self._observer
        emitted = 0
        if cb is not None:
            for ev_type, code, value in events:
                if ev_type == EV_SYN:
                    continue
                if ev_type == EV_REL and code in POINTER_REL_CODES:
                    if (
                        node.verified.subtype != "mouse"
                        or node.verified.device_id not in self._motion_ids
                    ):
                        continue
                if ev_type == EV_ABS and node.verified.subtype != "gamepad":
                    continue
                abs_range = (
                    node.verified.abs_ranges.get(code) if ev_type == EV_ABS else None
                )
                cb(
                    {
                        "type": "hid_raw",
                        "device_id": node.verified.device_id,
                        "event_type": ev_type,
                        "code": code,
                        "value": value,
                        "subtype": node.verified.subtype,
                        "abs_range": abs_range,
                    }
                )
                emitted += 1
        return emitted

    def rescan(self) -> None:
        """Re-verify every open node and discover newly authorized event nodes."""
        if self._closed:
            return
        # Close vanished or replaced identities before opening any new nodes, so
        # a renumbered last node still clears its previous input state.
        pending: list[VerifiedHidNode] = []
        seen_keys: set[str] = set()
        if self.dev_root.is_dir() and self.sysfs_root.is_dir():
            try:
                entries = sorted(self.dev_root.iterdir(), key=lambda p: p.name)
            except OSError:
                entries = []
            for entry in entries:
                if not _EVENT_NAME_RE.match(entry.name):
                    continue
                verified = verify_evdev_node(
                    entry,
                    self.sysfs_root,
                    self._approved_pairs,
                    allow_non_char=self.allow_non_char,
                )
                if verified is None:
                    continue
                key = str(entry)
                seen_keys.add(key)
                existing = self._nodes.get(key)
                if existing is not None:
                    if (
                        existing.verified.device_id == verified.device_id
                        and existing.verified.rdev == verified.rdev
                        and existing.verified.ino == verified.ino
                        and existing.verified.device_address == verified.device_address
                        and existing.verified.adapter_address
                        == verified.adapter_address
                    ):
                        if not existing.reader_attached:
                            try:
                                loop = asyncio.get_running_loop()
                                loop.add_reader(existing.fd, self._on_readable, key)
                                existing.reader_attached = True
                            except (RuntimeError, PermissionError, OSError):
                                pass
                        continue
                    self._close_node(key)
                pending.append(verified)
        for key in list(self._nodes):
            if key not in seen_keys:
                self._close_node(key)
        for verified in pending:
            self._open_verified(verified)
        for key in list(self._denied):
            if key not in seen_keys:
                self._denied.pop(key, None)
        for did in list(self._device_subtypes):
            if did not in self._approved_ids:
                self._device_subtypes.pop(did, None)
        self._emit_status_changes()

    def close(self) -> None:
        self._closed = True
        for key in list(self._nodes):
            self._close_node(key)
        self._denied.clear()
        self._last_status.clear()
