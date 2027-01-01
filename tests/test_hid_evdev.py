"""Unit tests for Linux evdev sysfs verification, node reuse, and permissions."""

import os
import struct
from pathlib import Path

from bluadio.hid_evdev import (
    EV_ABS,
    EV_KEY,
    EV_REL,
    EV_SYN,
    INPUT_EVENT_FORMAT,
    LinuxHidEvdevBackend,
    decode_input_events,
    hid_permission_recovery,
    verify_evdev_node,
)

ADP_ADDR = "02:00:00:00:00:10"
DEV_ADDR = "02:AA:BB:CC:DD:01"
OTHER_ADDR = "02:AA:BB:CC:DD:99"


def _pack(ev_type: int, code: int, value: int) -> bytes:
    return struct.pack(INPUT_EVENT_FORMAT, 0, 0, ev_type, code, value)


def _write_sysfs(
    sysfs_root: Path,
    event_name: str,
    *,
    bustype: str = "0005",
    uniq: str | None = DEV_ADDR,
    phys: str | None = ADP_ADDR,
    ev_cap: str = "3",
    key_cap: str = "0",
    rel_cap: str = "0",
    abs_cap: str = "0",
) -> Path:
    dev_dir = sysfs_root / event_name / "device"
    (dev_dir / "id").mkdir(parents=True, exist_ok=True)
    (dev_dir / "capabilities").mkdir(parents=True, exist_ok=True)
    (dev_dir / "id" / "bustype").write_text(bustype + "\n")
    if uniq is not None:
        (dev_dir / "uniq").write_text(uniq + "\n")
    if phys is not None:
        (dev_dir / "phys").write_text(phys + "\n")
    (dev_dir / "capabilities" / "ev").write_text(ev_cap + "\n")
    (dev_dir / "capabilities" / "key").write_text(key_cap + "\n")
    (dev_dir / "capabilities" / "rel").write_text(rel_cap + "\n")
    (dev_dir / "capabilities" / "abs").write_text(abs_cap + "\n")
    return dev_dir


def test_verify_evdev_node_accepts_bluetooth_and_rejects_others(tmp_path: Path):
    dev_root = tmp_path / "dev"
    sysfs_root = tmp_path / "sys"
    dev_root.mkdir()
    sysfs_root.mkdir()

    approved = {(ADP_ADDR, DEV_ADDR): ("dev-1", "bt-adp1")}

    # Approved Classic/BLE Bluetooth keyboard (phys with suffix)
    ev_bt = dev_root / "event0"
    ev_bt.write_bytes(b"")
    _write_sysfs(
        sysfs_root,
        "event0",
        bustype="0005",
        phys=f"{ADP_ADDR}/input0",
        uniq=DEV_ADDR.lower(),
        ev_cap="3",
        key_cap="40000002",  # bit 1 (KEY_ESC) + bit 30 (KEY_A)
    )
    node = verify_evdev_node(ev_bt, sysfs_root, approved, allow_non_char=True)
    assert node is not None
    assert node.device_id == "dev-1"
    assert node.subtype == "keyboard"

    # Mouse classified via REL_WHEEL (bit 8)
    ev_mouse = dev_root / "event1"
    ev_mouse.write_bytes(b"")
    _write_sysfs(
        sysfs_root,
        "event1",
        ev_cap="7",
        rel_cap="103",  # REL_X | REL_Y | REL_WHEEL
    )
    mnode = verify_evdev_node(ev_mouse, sysfs_root, approved, allow_non_char=True)
    assert mnode is not None and mnode.subtype == "mouse"

    # Gamepad requires a gamepad button as well as axes
    ev_pad = dev_root / "event2"
    ev_pad.write_bytes(b"")
    _write_sysfs(
        sysfs_root,
        "event2",
        ev_cap="b",
        key_cap="1000000000000 0 0 0 0",
        abs_cap="3",
    )
    gnode = verify_evdev_node(ev_pad, sysfs_root, approved, allow_non_char=True)
    assert gnode is not None and gnode.subtype == "gamepad"

    # USB (0003), built-in i8042 (0011), virtual (0006) rejected
    for idx, bus in enumerate(("0003", "0011", "0006"), start=3):
        ev_bad = dev_root / f"event{idx}"
        ev_bad.write_bytes(b"")
        _write_sysfs(sysfs_root, f"event{idx}", bustype=bus)
        assert (
            verify_evdev_node(ev_bad, sysfs_root, approved, allow_non_char=True) is None
        )

    # Missing uniq or phys rejected
    for idx, (u, p) in enumerate(((None, ADP_ADDR), (DEV_ADDR, None)), start=6):
        ev_miss = dev_root / f"event{idx}"
        ev_miss.write_bytes(b"")
        _write_sysfs(sysfs_root, f"event{idx}", uniq=u, phys=p)
        assert (
            verify_evdev_node(ev_miss, sysfs_root, approved, allow_non_char=True)
            is None
        )

    # Unapproved MAC rejected
    ev_un = dev_root / "event8"
    ev_un.write_bytes(b"")
    _write_sysfs(sysfs_root, "event8", uniq=OTHER_ADDR)
    assert verify_evdev_node(ev_un, sysfs_root, approved, allow_non_char=True) is None

    # Symlink rejected
    ev_link = dev_root / "event9"
    ev_link.symlink_to(ev_bt)
    _write_sysfs(sysfs_root, "event9")
    assert verify_evdev_node(ev_link, sysfs_root, approved, allow_non_char=True) is None

    # Real char device requirement blocks regular file by default
    assert verify_evdev_node(ev_bt, sysfs_root, approved, allow_non_char=False) is None


def test_decode_input_events_handles_partial_frames():
    raw = _pack(EV_KEY, 164, 1) + _pack(EV_SYN, 0, 0) + b"\x01\x02\x03"
    events, rest = decode_input_events(raw)
    assert events == [(EV_KEY, 164, 1), (EV_SYN, 0, 0)]
    assert rest == b"\x01\x02\x03"


def test_backend_reads_events_drops_pointer_and_detects_node_reuse(tmp_path: Path):
    dev_root = tmp_path / "dev"
    sysfs_root = tmp_path / "sys"
    dev_root.mkdir()
    sysfs_root.mkdir()

    fifo = dev_root / "event0"
    os.mkfifo(fifo)
    _write_sysfs(sysfs_root, "event0", ev_cap="7", rel_cap="103")

    backend = LinuxHidEvdevBackend(
        dev_root=dev_root, sysfs_root=sysfs_root, allow_non_char=True
    )
    events: list[dict] = []
    backend.set_observer(events.append)
    backend.sync_approved(
        [
            {
                "device_id": "dev-1",
                "adapter_id": "bt-adp1",
                "adapter_address": ADP_ADDR,
                "address": DEV_ADDR,
                "enabled": True,
            }
        ]
    )
    assert backend.status("dev-1")["state"] == "connected"

    # Write pointer move (REL_X, REL_Y) + scroll wheel + key press
    wfd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
    try:
        os.write(
            wfd,
            _pack(EV_REL, 0, 120)
            + _pack(EV_REL, 1, -45)
            + _pack(EV_REL, 8, 1)
            + _pack(EV_KEY, 164, 1)
            + _pack(EV_SYN, 0, 0),
        )
        count = backend.read_now(str(fifo))
        assert count == 2
        raw_ev = [e for e in events if e["type"] == "hid_raw"]
        assert [(e["event_type"], e["code"], e["value"]) for e in raw_ev] == [
            (EV_REL, 8, 1),
            (EV_KEY, 164, 1),
        ]

        backend.sync_approved(
            [
                {
                    "device_id": "dev-1",
                    "adapter_id": "bt-adp1",
                    "adapter_address": ADP_ADDR,
                    "address": DEV_ADDR,
                    "enabled": True,
                    "motion": True,
                }
            ]
        )
        events.clear()
        os.write(wfd, _pack(EV_REL, 0, 4) + _pack(EV_REL, 1, -3))
        assert backend.read_now(str(fifo)) == 2
        assert [ev["value"] for ev in events if ev["type"] == "hid_raw"] == [4, -3]

        # Node number reused by a USB device: next read drops node and emits no event
        _write_sysfs(sysfs_root, "event0", bustype="0003")
        os.write(wfd, _pack(EV_KEY, 28, 1))
        events.clear()
        assert backend.read_now(str(fifo)) == 0
        assert not [e for e in events if e["type"] == "hid_raw"]
        assert backend.status("dev-1")["state"] == "unavailable"
    finally:
        os.close(wfd)
        backend.close()


def test_backend_permission_denied_reports_recovery_without_affecting_other_devices(
    tmp_path: Path, monkeypatch
):
    dev_root = tmp_path / "dev"
    sysfs_root = tmp_path / "sys"
    dev_root.mkdir()
    sysfs_root.mkdir()

    ev_denied = dev_root / "event0"
    ev_denied.write_bytes(b"")
    _write_sysfs(sysfs_root, "event0", uniq=DEV_ADDR)

    ev_ok = dev_root / "event1"
    ev_ok.write_bytes(b"")
    _write_sysfs(sysfs_root, "event1", uniq=OTHER_ADDR)

    real_open = os.open

    def fake_open(path, flags, *args):
        if Path(path) == ev_denied:
            raise PermissionError(13, "Permission denied")
        return real_open(path, flags, *args)

    monkeypatch.setattr(os, "open", fake_open)

    backend = LinuxHidEvdevBackend(
        dev_root=dev_root, sysfs_root=sysfs_root, allow_non_char=True
    )
    try:
        backend.sync_approved(
            [
                {
                    "device_id": "dev-denied",
                    "adapter_id": "bt-adp1",
                    "adapter_address": ADP_ADDR,
                    "address": DEV_ADDR,
                    "enabled": True,
                },
                {
                    "device_id": "dev-ok",
                    "adapter_id": "bt-adp1",
                    "adapter_address": ADP_ADDR,
                    "address": OTHER_ADDR,
                    "enabled": True,
                },
            ]
        )
        denied_st = backend.status("dev-denied")
        assert denied_st["state"] == "permission_denied"
        assert denied_st["permission_state"] == "permission_denied"
        assert "setfacl" in denied_st["recovery"]
        assert "To revoke" in denied_st["recovery"]
        assert (
            "without adding the user to the global input group" in denied_st["recovery"]
        )
        assert backend.status("dev-ok")["state"] == "connected"
    finally:
        backend.close()


def test_permission_recovery_mentions_uaccess_and_revocation():
    msg = hid_permission_recovery("/dev/input/event7")
    assert "uaccess" in msg
    assert "headless systemd" in msg
    assert "/dev/input/event7" in msg
    assert "setfacl -x" in msg
    assert "global input group" in msg


async def test_multi_node_secondary_denied_and_reader_reattach(
    tmp_path: Path, monkeypatch
):
    """P2 #8 / P3 #11: secondary denied node stays visible; rescan attaches reader later."""
    dev_root = tmp_path / "dev"
    sysfs_root = tmp_path / "sys"
    dev_root.mkdir()
    sysfs_root.mkdir()

    fifo = dev_root / "event0"
    os.mkfifo(fifo)
    _write_sysfs(sysfs_root, "event0", uniq=DEV_ADDR)

    ev_denied = dev_root / "event1"
    ev_denied.write_bytes(b"")
    _write_sysfs(sysfs_root, "event1", uniq=DEV_ADDR)

    real_open = os.open

    def fake_open(path, flags, *args):
        if Path(path) == ev_denied:
            raise PermissionError(13, "Permission denied")
        return real_open(path, flags, *args)

    monkeypatch.setattr(os, "open", fake_open)

    backend = LinuxHidEvdevBackend(
        dev_root=dev_root, sysfs_root=sysfs_root, allow_non_char=True
    )
    try:
        # Simulate opening while no reader was attached yet, then rescan inside loop.
        backend.sync_approved(
            [
                {
                    "device_id": "dev-combo",
                    "adapter_id": "bt-adp1",
                    "adapter_address": ADP_ADDR,
                    "address": DEV_ADDR,
                    "enabled": True,
                }
            ]
        )
        st = backend.status("dev-combo")
        assert st["state"] == "connected"
        assert st["permission_state"] == "permission_denied"
        assert st["recovery"] is not None

        node = backend._nodes[str(fifo)]
        if node.reader_attached:
            import asyncio

            asyncio.get_running_loop().remove_reader(node.fd)
            node.reader_attached = False
        backend.rescan()
        assert backend._nodes[str(fifo)].reader_attached is True
    finally:
        backend.close()


def test_absolute_pointer_events_are_dropped_before_dispatch(tmp_path: Path):
    dev_root, sysfs_root = tmp_path / "dev", tmp_path / "sys"
    dev_root.mkdir()
    sysfs_root.mkdir()
    fifo = dev_root / "event0"
    os.mkfifo(fifo)
    # BTN_TOUCH and ABS_X/Y, even when gamepad buttons are also advertised.
    _write_sysfs(
        sysfs_root,
        "event0",
        ev_cap="b",
        key_cap="400 1000000000000 0 0 0 0",
        abs_cap="3",
    )
    backend = LinuxHidEvdevBackend(
        dev_root=dev_root, sysfs_root=sysfs_root, allow_non_char=True
    )
    events = []
    backend.set_observer(events.append)
    backend.sync_approved(
        [
            {
                "device_id": "dev-1",
                "adapter_id": "bt-adp1",
                "adapter_address": ADP_ADDR,
                "address": DEV_ADDR,
                "enabled": True,
            }
        ]
    )
    assert backend.status("dev-1")["subtype"] != "gamepad"
    fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
    try:
        os.write(fd, _pack(EV_ABS, 0, 20000) + _pack(EV_ABS, 1, 10000))
        assert backend.read_now(str(fifo)) == 0
        assert not [event for event in events if event["type"] == "hid_raw"]
    finally:
        os.close(fd)
        backend.close()


def test_same_scan_node_replacement_reports_loss_and_recovery(tmp_path: Path):
    dev_root, sysfs_root = tmp_path / "dev", tmp_path / "sys"
    dev_root.mkdir()
    sysfs_root.mkdir()
    node = dev_root / "event0"
    node.write_bytes(b"")
    _write_sysfs(sysfs_root, "event0")
    backend = LinuxHidEvdevBackend(
        dev_root=dev_root, sysfs_root=sysfs_root, allow_non_char=True
    )
    events = []
    backend.set_observer(events.append)
    backend.sync_approved(
        [
            {
                "device_id": "dev-1",
                "adapter_id": "bt-adp1",
                "adapter_address": ADP_ADDR,
                "address": DEV_ADDR,
                "enabled": True,
            }
        ]
    )
    events.clear()
    node.unlink()
    node.write_bytes(b"replacement")
    backend.rescan()
    assert [event["state"] for event in events if event["type"] == "hid_status"] == [
        "unavailable",
        "connected",
    ]
    backend.close()


def test_gamepad_absolute_events_are_dispatched(tmp_path: Path):
    dev_root, sysfs_root = tmp_path / "dev", tmp_path / "sys"
    dev_root.mkdir()
    sysfs_root.mkdir()
    fifo = dev_root / "event0"
    os.mkfifo(fifo)
    _write_sysfs(
        sysfs_root, "event0", ev_cap="b", key_cap="1000000000000 0 0 0 0", abs_cap="3"
    )
    backend = LinuxHidEvdevBackend(
        dev_root=dev_root, sysfs_root=sysfs_root, allow_non_char=True
    )
    events = []
    backend.set_observer(events.append)
    backend.sync_approved(
        [
            {
                "device_id": "dev-1",
                "adapter_id": "bt-adp1",
                "adapter_address": ADP_ADDR,
                "address": DEV_ADDR,
                "enabled": True,
            }
        ]
    )
    fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
    try:
        os.write(fd, _pack(EV_ABS, 0, 20000))
        assert backend.read_now(str(fifo)) == 1
        assert [event["value"] for event in events if event["type"] == "hid_raw"] == [
            20000
        ]
    finally:
        os.close(fd)
        backend.close()


def test_renumbered_last_node_reports_loss_before_recovery(tmp_path: Path):
    dev_root, sysfs_root = tmp_path / "dev", tmp_path / "sys"
    dev_root.mkdir()
    sysfs_root.mkdir()
    old = dev_root / "event1"
    old.write_bytes(b"")
    _write_sysfs(sysfs_root, "event1")
    backend = LinuxHidEvdevBackend(
        dev_root=dev_root, sysfs_root=sysfs_root, allow_non_char=True
    )
    events = []
    backend.set_observer(events.append)
    backend.sync_approved(
        [
            {
                "device_id": "dev-1",
                "adapter_id": "bt-adp1",
                "adapter_address": ADP_ADDR,
                "address": DEV_ADDR,
                "enabled": True,
            }
        ]
    )
    events.clear()
    old.unlink()
    (dev_root / "event0").write_bytes(b"")
    _write_sysfs(sysfs_root, "event0")
    backend.rescan()
    assert [event["state"] for event in events if event["type"] == "hid_status"] == [
        "unavailable",
        "connected",
    ]
    backend.close()
