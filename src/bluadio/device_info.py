"""Passive hardware and software metadata extraction without exposing MAC addresses."""

from __future__ import annotations

import platform
import re
from pathlib import Path
from typing import Any

_MAC_RE = re.compile(
    r"(?i)(?:(?<![0-9a-f])(?:[0-9a-f]{2}[:_-]){5}[0-9a-f]{2}(?![0-9a-f])"
    r"|(?<![0-9a-f])[0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4}(?![0-9a-f]))"
)
_MODALIAS_RE = re.compile(
    r"^(bluetooth|usb):v([0-9A-Fa-f]{4})p([0-9A-Fa-f]{4})d([0-9A-Fa-f]{4})"
)
_HEX_ID_RE = re.compile(r"^(?:0x)?([0-9A-Fa-f]{1,4})$")

_GENERIC_DMI_VALUES = frozenset(
    {
        "",
        "none",
        "n/a",
        "unknown",
        "default string",
        "to be filled by o.e.m.",
        "system product name",
        "system manufacturer",
        "system version",
        "base board product name",
        "o.e.m.",
        "not specified",
        "not applicable",
        "chassis manufacturer",
    }
)

_USB_IDS_PATHS = (
    Path("/usr/share/misc/usb.ids"),
    Path("/usr/share/hwdata/usb.ids"),
)

# Verified Bluetooth SIG Company Identifiers only (no USB VIDs or GATT UUIDs).
BT_VENDORS: dict[int, str] = {
    0x0002: "Intel",
    0x0006: "Microsoft",
    0x000A: "Qualcomm",
    0x000F: "Broadcom",
    0x001D: "Qualcomm",
    0x0046: "MediaTek",
    0x004C: "Apple",
    0x0057: "Harman",
    0x0059: "Nordic Semiconductor",
    0x005D: "Realtek",
    0x0075: "Samsung",
    0x0087: "Garmin",
    0x009E: "Bose",
    0x00E0: "Google",
    0x0103: "Bang & Olufsen",
    0x012D: "Sony",
    0x01DA: "Logitech",
    0x027D: "Huawei",
    0x02E5: "Espressif",
    0x038F: "Xiaomi",
    0x0494: "Sennheiser",
    0x0553: "Nintendo",
    0x05A7: "Sonos",
    0x0618: "Audio-Technica",
    0x068E: "Razer",
    0x07E0: "Edifier",
    0x0CC2: "Anker",
}

# USB-IF Vendor IDs (common audio interfaces, DACs, peripherals, and SBC vendors).
USB_VENDORS: dict[int, str] = {
    0x041E: "Creative",
    0x045E: "Microsoft",
    0x046D: "Logitech",
    0x0471: "Philips",
    0x0499: "Yamaha",
    0x04E8: "Samsung",
    0x054C: "Sony",
    0x057E: "Nintendo",
    0x0582: "Roland",
    0x05AC: "Apple",
    0x062A: "MosArt",
    0x0763: "M-Audio",
    0x08BB: "Texas Instruments",
    0x0955: "NVIDIA",
    0x0A12: "Qualcomm",
    0x0B05: "ASUS",
    0x0BDA: "Realtek",
    0x0D8C: "C-Media",
    0x0E8D: "MediaTek",
    0x0F0D: "HORI",
    0x1038: "SteelSeries",
    0x1235: "Focusrite",
    0x1397: "Behringer",
    0x1532: "Razer",
    0x154E: "Denon",
    0x17EF: "Lenovo",
    0x18D1: "Google",
    0x1915: "Nordic Semiconductor",
    0x1B1C: "Corsair",
    0x20B1: "XMOS",
    0x2207: "Rockchip",
    0x2357: "TP-Link",
    0x2717: "Xiaomi",
    0x28DE: "Valve",
    0x2972: "FiiO",
    0x2DC8: "8BitDo",
    0x2E8A: "Raspberry Pi",
    0x303A: "Espressif",
    0x3434: "Keychron",
    0x8086: "Intel",
}

_SBC_PREFIX_VENDORS: tuple[tuple[str, str], ...] = (
    ("raspberry pi", "Raspberry Pi"),
    ("orange pi", "Orange Pi"),
    ("radxa", "Radxa"),
    ("nanopi", "FriendlyElec"),
    ("friendlyelec", "FriendlyElec"),
    ("beagleboard", "BeagleBoard"),
    ("beaglebone", "BeagleBoard"),
    ("nvidia jetson", "NVIDIA"),
)

_ICON_TYPES: dict[str, str] = {
    "audio-headset": "Bluetooth Headset",
    "audio-headphones": "Bluetooth Headphones",
    "audio-speakers": "Bluetooth Speaker",
    "audio-card": "Bluetooth Audio",
    "input-keyboard": "Bluetooth Keyboard",
    "input-mouse": "Bluetooth Mouse",
    "input-gaming": "Bluetooth Gamepad",
    "input-tablet": "Bluetooth Tablet",
}


def clean_text(value: object, *, limit: int = 100) -> str:
    """Return printable trimmed text, dropping strings containing MAC addresses."""
    if not isinstance(value, str):
        return ""
    cleaned = "".join(ch for ch in value if ch.isprintable()).strip()
    if not cleaned or _MAC_RE.search(cleaned):
        return ""
    return cleaned[:limit]


def trim_utf8(value: str, limit: int = 64) -> str:
    """Truncate a string without splitting UTF-8 code points."""
    if len(value.encode("utf-8")) <= limit:
        return value
    out: list[str] = []
    used = 0
    for ch in value:
        size = len(ch.encode("utf-8"))
        if used + size > limit:
            break
        out.append(ch)
        used += size
    return "".join(out).strip()


_USB_IDS_CACHE: dict[int, str] | None = None
_HOST_INFO_CACHE: dict[str, str] | None = None


def sanitize_device_info(value: object) -> dict[str, str]:
    """Sanitize a device_info mapping, keeping only clean non-empty string values."""
    if not isinstance(value, dict):
        return {}
    cleaned: dict[str, str] = {}
    for k, v in value.items():
        if not isinstance(k, str):
            continue
        text = clean_text(v, limit=100)
        if text:
            cleaned[k] = text
    return cleaned


def _parse_id(value: object) -> int | None:
    if type(value) is int:
        return value if 0 <= value <= 0xFFFF else None
    if not isinstance(value, str):
        return None
    match = _HEX_ID_RE.fullmatch(value.strip())
    if not match:
        return None
    return int(match.group(1), 16)


def _load_usb_ids() -> dict[int, str]:
    global _USB_IDS_CACHE
    if _USB_IDS_CACHE is not None:
        return _USB_IDS_CACHE
    vendors: dict[int, str] = {}
    saw_transient_error = False
    for path in _USB_IDS_PATHS:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except FileNotFoundError:
            continue
        except OSError:
            saw_transient_error = True
            continue
        for line in text.splitlines():
            if not line or line.startswith(("#", "\t", " ")):
                continue
            if len(line) > 6 and line[4:6] == "  ":
                vid = _parse_id(line[:4])
                if vid is not None:
                    name = clean_text(line[6:], limit=64)
                    if name:
                        vendors[vid] = name
        if vendors:
            _USB_IDS_CACHE = vendors
            break
    if not vendors and not saw_transient_error:
        _USB_IDS_CACHE = {}
    return vendors


def lookup_bt_vendor(vendor_id: int) -> str:
    """Resolve a Bluetooth SIG company identifier to a human-readable vendor name."""
    return BT_VENDORS.get(vendor_id, "")


def lookup_usb_vendor(vendor_id: int) -> str:
    """Resolve a USB vendor ID using the built-in table and optional system usb.ids."""
    if name := USB_VENDORS.get(vendor_id):
        return name
    return _load_usb_ids().get(vendor_id, "")


def _clean_dmi(value: str) -> str:
    cleaned = clean_text(value.replace("\x00", ""), limit=100)
    if cleaned.casefold() in _GENERIC_DMI_VALUES:
        return ""
    return cleaned


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _read_os_pretty_name(path: Path) -> str:
    for line in _read_text(path).splitlines():
        if line.startswith("PRETTY_NAME="):
            raw = line.split("=", 1)[1].strip().strip('"').strip("'")
            return clean_text(raw, limit=80)
    return ""


def _read_host_info(
    proc_model_path: Path = Path("/proc/device-tree/model"),
    dmi_dir: Path = Path("/sys/class/dmi/id"),
    os_release_path: Path = Path("/etc/os-release"),
    arch: str | None = None,
) -> dict[str, str]:
    info: dict[str, str] = {}
    model = _clean_dmi(_read_text(proc_model_path))
    if not model:
        model = _clean_dmi(_read_text(dmi_dir / "product_name"))
    if not model:
        model = _clean_dmi(_read_text(dmi_dir / "board_name"))
    vendor = _clean_dmi(_read_text(dmi_dir / "sys_vendor"))
    if not vendor and model:
        lower = model.casefold()
        for prefix, name in _SBC_PREFIX_VENDORS:
            if lower.startswith(prefix):
                vendor = name
                break
    os_name = _read_os_pretty_name(os_release_path)
    machine = clean_text(platform.machine() if arch is None else arch, limit=32)
    if vendor:
        info["manufacturer"] = vendor
    if model:
        info["model"] = model
    if machine:
        info["arch"] = machine
    if os_name:
        info["os"] = os_name
    return info


def host_info() -> dict[str, str]:
    """Return cached read-only host hardware/OS metadata for the proxy device."""
    global _HOST_INFO_CACHE
    if _HOST_INFO_CACHE is not None:
        return dict(_HOST_INFO_CACHE)
    info = _read_host_info()
    if info:
        _HOST_INFO_CACHE = info
    return dict(info)


def preload_metadata() -> None:
    """Warm host metadata and optional usb.ids off the asyncio event loop."""
    host_info()
    _load_usb_ids()


def _format_bcd_version(dev_hex: str) -> str:
    if dev_hex.isdigit():
        return f"{int(dev_hex[:2])}.{int(dev_hex[2])}.{int(dev_hex[3])}"
    return f"{int(dev_hex[:2], 16)}.{int(dev_hex[2], 16)}.{int(dev_hex[3], 16)}"


def parse_modalias(modalias: object) -> dict[str, str]:
    """Parse BlueZ/Linux modalias string into vendor, model_id, and hw_version."""
    if not isinstance(modalias, str):
        return {}
    match = _MODALIAS_RE.match(modalias.strip())
    if not match:
        return {}
    source, vid_hex, pid_hex, dev_hex = match.groups()
    vid = int(vid_hex, 16)
    dev_ver = int(dev_hex, 16)
    info: dict[str, str] = {
        "model_id": f"{source}:{vid_hex.upper()}:{pid_hex.upper()}",
    }
    vendor = lookup_bt_vendor(vid) if source == "bluetooth" else lookup_usb_vendor(vid)
    if vendor:
        info["manufacturer"] = vendor
    if dev_ver:
        info["hw_version"] = _format_bcd_version(dev_hex)
    return info


def bluetooth_device_type(props: dict[str, Any]) -> str:
    """Infer a concise Bluetooth device category from cached BlueZ properties."""
    icon = props.get("Icon")
    if isinstance(icon, str) and icon in _ICON_TYPES:
        return _ICON_TYPES[icon]
    device_class = props.get("Class")
    if type(device_class) is int:
        major = device_class & 0x1F00
        minor = device_class & 0x00FC
        if major == 0x0400:
            if minor in (0x0004, 0x0008):
                return "Bluetooth Headset"
            if minor == 0x0018:
                return "Bluetooth Headphones"
            if minor in (0x0014, 0x001C, 0x0024):
                return "Bluetooth Speaker"
            return "Bluetooth Audio"
        if major == 0x0500:
            if (minor & 0xC0) == 0x40:
                return "Bluetooth Keyboard"
            if (minor & 0xC0) == 0x80:
                return "Bluetooth Mouse"
            if (minor & 0x3C) in (0x04, 0x08):
                return "Bluetooth Gamepad"
            return "Bluetooth Input"
    appearance = props.get("Appearance")
    if type(appearance) is int:
        if 0x03C0 <= appearance <= 0x03FF:
            if appearance == 0x03C1:
                return "Bluetooth Keyboard"
            if appearance == 0x03C2:
                return "Bluetooth Mouse"
            if appearance in (0x03C3, 0x03C4):
                return "Bluetooth Gamepad"
            return "Bluetooth Input"
        if 0x0840 <= appearance <= 0x087F:
            if appearance == 0x0842:
                return "Bluetooth Soundbar"
            if appearance == 0x0845:
                return "Bluetooth Speakerphone"
            if appearance in (0x0841, 0x0843, 0x0844):
                return "Bluetooth Speaker"
            return "Bluetooth Audio"
        if 0x0940 <= appearance <= 0x097F:
            if appearance == 0x0941:
                return "Bluetooth Earbuds"
            if appearance == 0x0942:
                return "Bluetooth Headset"
            if appearance == 0x0943:
                return "Bluetooth Headphones"
            return "Bluetooth Audio"
    return ""


def bluetooth_device_info(props: dict[str, Any]) -> dict[str, str]:
    """Extract passive metadata from cached org.bluez.Device1 properties."""
    info = parse_modalias(props.get("Modalias"))
    if "manufacturer" not in info:
        raw_mfr = props.get("ManufacturerData")
        if isinstance(raw_mfr, dict):
            for company_id in raw_mfr:
                cid = _parse_id(company_id)
                if cid is not None and (vendor := lookup_bt_vendor(cid)):
                    info["manufacturer"] = vendor
                    break
    if model := clean_text(props.get("Name"), limit=100):
        info["model"] = model
    if device_type := bluetooth_device_type(props):
        info["device_type"] = device_type
    return info


def _format_bus(value: object) -> str:
    bus = clean_text(value, limit=32).lower()
    if bus == "usb":
        return "USB"
    if bus == "pci":
        return "PCI"
    if bus == "platform":
        return "Onboard"
    return clean_text(value, limit=32)


def wired_device_info(
    kind: str, node_props: dict[str, Any], dev_props: dict[str, Any]
) -> dict[str, str]:
    """Extract metadata from PipeWire node and device properties for wired outputs."""
    info: dict[str, str] = {}
    vid = _parse_id(dev_props.get("device.vendor.id"))
    pid = _parse_id(dev_props.get("device.product.id"))
    manufacturer = clean_text(
        dev_props.get("device.vendor.name") or node_props.get("device.vendor.name"),
        limit=100,
    )
    if not manufacturer and vid is not None:
        manufacturer = lookup_usb_vendor(vid)
    model = clean_text(
        dev_props.get("device.product.name")
        or node_props.get("node.description")
        or dev_props.get("device.description")
        or kind,
        limit=100,
    )
    if vid is not None and pid is not None:
        bus = clean_text(dev_props.get("device.bus"), limit=16).lower() or "usb"
        model_id = f"{bus}:{vid:04X}:{pid:04X}"
    else:
        model_id = clean_text(
            node_props.get("api.alsa.card.name") or dev_props.get("api.alsa.card.name"),
            limit=100,
        )
    hw_version = clean_text(
        node_props.get("api.alsa.card.longname")
        or dev_props.get("api.alsa.card.longname"),
        limit=100,
    ) or _format_bus(dev_props.get("device.bus"))
    output_type = clean_text(kind, limit=32)
    if manufacturer:
        info["manufacturer"] = manufacturer
    if model:
        info["model"] = model
    if model_id:
        info["model_id"] = model_id
    if hw_version:
        info["hw_version"] = hw_version
    if output_type:
        info["output_type"] = output_type
    return info
