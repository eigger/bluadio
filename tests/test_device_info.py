"""Tests for passive host, Bluetooth, PipeWire, and Sendspin device metadata."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from bluadio.bluez import BlueZ
from bluadio.device_info import (
    _read_host_info,
    bluetooth_device_info,
    clean_text,
    parse_modalias,
    trim_utf8,
    wired_device_info,
)
from bluadio.graph import DEVICE, NODE, Graph, wired_outputs
from bluadio.runtime import Database
from bluadio.sendspin import SendspinManager
from bluadio.sendspin_client import AioSendspinTransport


def test_clean_text_and_trim_utf8() -> None:
    assert clean_text("  WH-1000XM5\x00\n ") == "WH-1000XM5"
    assert clean_text("Speaker AA:BB:CC:DD:EE:FF") == ""
    assert clean_text("dev-11-22-33-44-55-66") == ""
    assert clean_text("dev 11-22-33-44-55-66") == ""
    assert clean_text("Speaker_AA_BB_CC_DD_EE_FF") == ""
    assert clean_text("dev_AA_BB_CC_DD_EE_FF") == ""
    assert clean_text("addr aabb.ccdd.eeff") == ""
    assert clean_text(None) == ""

    korean = "거실 스피커 " * 10
    trimmed = trim_utf8(korean, 64)
    assert len(trimmed.encode("utf-8")) <= 64
    assert trimmed.encode("utf-8").decode("utf-8") == trimmed


def test_read_host_info_sbc_and_dmi(tmp_path: Path) -> None:
    proc_model = tmp_path / "model"
    proc_model.write_text("Raspberry Pi 5 Model B Rev 1.0\x00", encoding="utf-8")
    dmi = tmp_path / "dmi"
    dmi.mkdir()
    os_release = tmp_path / "os-release"
    os_release.write_text(
        'NAME="Debian"\nPRETTY_NAME="Debian GNU/Linux 13 (trixie)"\n',
        encoding="utf-8",
    )
    info = _read_host_info(proc_model, dmi, os_release, arch="aarch64")
    assert info == {
        "manufacturer": "Raspberry Pi",
        "model": "Raspberry Pi 5 Model B Rev 1.0",
        "arch": "aarch64",
        "os": "Debian GNU/Linux 13 (trixie)",
    }

    # Generic DMI placeholders are ignored.
    proc_model.unlink()
    (dmi / "sys_vendor").write_text("To Be Filled By O.E.M.\n", encoding="utf-8")
    (dmi / "product_name").write_text("System Product Name\n", encoding="utf-8")
    (dmi / "board_name").write_text("NUC13ANHi5\n", encoding="utf-8")
    info_x86 = _read_host_info(proc_model, dmi, os_release, arch="x86_64")
    assert info_x86 == {
        "model": "NUC13ANHi5",
        "arch": "x86_64",
        "os": "Debian GNU/Linux 13 (trixie)",
    }


def test_parse_modalias_and_bluetooth_device_info() -> None:
    # Verified Bluetooth SIG Company IDs (Sony = 0x012D, Harman = 0x0057, Edifier = 0x07E0).
    assert parse_modalias("bluetooth:v012Dp0DE1d0102") == {
        "model_id": "bluetooth:012D:0DE1",
        "manufacturer": "Sony",
        "hw_version": "1.0.2",
    }
    assert parse_modalias("bluetooth:v0057p0001d0000")["manufacturer"] == "Harman"
    assert parse_modalias("bluetooth:v07E0p0001d0000")["manufacturer"] == "Edifier"
    # BCD decoding (d1000 -> 10.0.0, d1200 -> 12.0.0, non-BCD falls back to hex).
    assert parse_modalias("bluetooth:v012Dp0DE1d1000")["hw_version"] == "10.0.0"
    assert parse_modalias("bluetooth:v012Dp0DE1d1200")["hw_version"] == "12.0.0"
    assert parse_modalias("bluetooth:v012Dp0DE1d0A10")["hw_version"] == "10.1.0"
    # USB VID 0x054C is Sony; must NOT be mislabeled under BT SIG.
    assert "manufacturer" not in parse_modalias("bluetooth:v054Cp0DE1d0100")
    assert parse_modalias("usb:v2972p0047d0000") == {
        "model_id": "usb:2972:0047",
        "manufacturer": "FiiO",
    }
    assert parse_modalias("invalid") == {}

    bt = bluetooth_device_info(
        {
            "Name": "WH-1000XM5",
            "Modalias": "bluetooth:v012Dp0DE1d0210",
            "Icon": "audio-headphones",
        }
    )
    assert bt == {
        "model_id": "bluetooth:012D:0DE1",
        "manufacturer": "Sony",
        "hw_version": "2.1.0",
        "model": "WH-1000XM5",
        "device_type": "Bluetooth Headphones",
    }

    # Verified GAP Appearance mappings for Audio Sink (0x0840-0x087F) and Wearable Audio (0x0940-0x097F).
    assert bluetooth_device_info({"Appearance": 0x0842}) == {
        "device_type": "Bluetooth Soundbar"
    }
    assert bluetooth_device_info({"Appearance": 0x0843}) == {
        "device_type": "Bluetooth Speaker"
    }
    assert bluetooth_device_info({"Appearance": 0x0941}) == {
        "device_type": "Bluetooth Earbuds"
    }
    assert bluetooth_device_info({"Appearance": 0x0942}) == {
        "device_type": "Bluetooth Headset"
    }
    assert bluetooth_device_info({"Appearance": 0x0943}) == {
        "device_type": "Bluetooth Headphones"
    }

    # BLE ManufacturerData fallback and CoD/Appearance inference.
    ble_info = bluetooth_device_info(
        {
            "Name": "Keychron K2",
            "ManufacturerData": {0x004C: b"\x01\x02"},
            "Appearance": 0x03C1,
        }
    )
    assert ble_info == {
        "manufacturer": "Apple",
        "model": "Keychron K2",
        "device_type": "Bluetooth Keyboard",
    }

    # MAC addresses (colon and underscore) in Name are dropped.
    redacted = bluetooth_device_info(
        {
            "Name": "Speaker AA:BB:CC:DD:EE:FF",
            "Class": 0x240414,
        }
    )
    assert redacted == {"device_type": "Bluetooth Speaker"}
    assert bluetooth_device_info({"Name": "dev_AA_BB_CC_DD_EE_FF"}) == {}


def test_wired_device_info_and_graph_metadata() -> None:
    dev_props = {
        "device.api": "alsa",
        "device.name": "alsa_card.usb-FiiO_K5_Pro-00",
        "device.bus": "usb",
        "device.vendor.id": "0x2972",
        "device.product.id": "0x0047",
        "device.vendor.name": "FiiO",
        "device.product.name": "K5 Pro",
        "device.description": "FiiO K5 Pro",
    }
    node_props = {
        "media.class": "Audio/Sink",
        "node.name": "alsa_output.usb-FiiO_K5_Pro-00.analog-stereo",
        "node.description": "FiiO K5 Pro Analog Stereo",
        "object.serial": 42,
        "device.id": 7,
        "api.alsa.card.name": "FiiO K5 Pro",
        "api.alsa.card.longname": "FiiO K5 Pro at usb-0000:01:00.0-1",
    }
    info = wired_device_info("USB DAC", node_props, dev_props)
    assert info == {
        "manufacturer": "FiiO",
        "model": "K5 Pro",
        "model_id": "usb:2972:0047",
        "hw_version": "FiiO K5 Pro at usb-0000:01:00.0-1",
        "output_type": "USB DAC",
    }

    graph = Graph()
    graph.apply(
        [
            {"id": 7, "type": DEVICE, "info": {"props": dev_props}},
            {"id": 8, "type": NODE, "info": {"props": node_props}},
        ]
    )
    # Existing outputs() 3-tuple contract is preserved.
    ((key, (kind, label, sink)),) = graph.outputs().items()
    assert kind == "USB DAC"
    assert label == "FiiO K5 Pro Analog Stereo"
    assert sink.id == 8

    adapters = wired_outputs(graph)
    assert len(adapters) == 1
    assert adapters[0]["adapter_id"] == key
    assert adapters[0]["device_info"] == info


def test_bluez_device_metadata_and_snapshot() -> None:
    bluez = BlueZ()
    bluez.paths["bt-1"] = "/org/bluez/hci0"
    bluez.devices["/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF"] = {
        "Adapter": "/org/bluez/hci0",
        "Address": "AA:BB:CC:DD:EE:FF",
        "Name": "DitooPro",
        "Paired": True,
        "Connected": False,
        "UUIDs": ["0000110b-0000-1000-8000-00805f9b34fb"],
        "Modalias": "bluetooth:v012Dp0001d0100",
        "Icon": "audio-speakers",
    }
    meta = bluez.device_metadata("bt-1", "aa:bb:cc:dd:ee:ff")
    assert meta == {
        "model_id": "bluetooth:012D:0001",
        "manufacturer": "Sony",
        "hw_version": "1.0.0",
        "model": "DitooPro",
        "device_type": "Bluetooth Speaker",
    }
    snap = bluez.device_snapshot("bt-1", "AA:BB:CC:DD:EE:FF")
    assert snap is not None
    assert snap["device_info"] == meta
    assert bluez.device_metadata("bt-missing", "AA:BB:CC:DD:EE:FF") == {}


def test_sendspin_manager_speaker_device_info(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.sqlite")
    try:

        class FakeProxy:
            def __init__(self, speakers: dict[str, dict]) -> None:
                self._speakers = speakers

            def speaker(self, sid: str) -> dict:
                return self._speakers[sid]

        speakers = {
            "sid-bt": {
                "device_info": {
                    "manufacturer": "Sony",
                    "model": "WH-1000XM5",
                }
            },
            "sid-wired": {
                "output_type": "USB DAC",
                "device_info": {"model": "K5 Pro", "manufacturer": "FiiO"},
            },
            "sid-fallback": {},
        }
        mgr = SendspinManager(
            db,
            lambda: 0.0,
            transport=None,
            output_factory=None,
            proxy_provider=lambda: FakeProxy(speakers),
            has_subscribers=lambda: False,
            is_maintenance=lambda: False,
        )
        expected_ver = "0.19.1"
        with patch("bluadio.sendspin._bluadio_sw_version", return_value=expected_ver):
            assert mgr._speaker_device_info("sid-bt", {"device_name": "old"}) == {
                "manufacturer": "Sony",
                "product_name": "WH-1000XM5",
                "software_version": expected_ver,
            }
            # Partial speaker_info merges over route_info without discarding fields.
            speakers["sid-partial"] = {"device_info": {"manufacturer": "Bose"}}
            assert mgr._speaker_device_info(
                "sid-partial",
                {"device_info": {"model": "SoundLink Flex"}},
            ) == {
                "manufacturer": "Bose",
                "product_name": "SoundLink Flex",
                "software_version": expected_ver,
            }
            assert mgr._speaker_device_info(
                "sid-wired", {"output_type": "USB DAC", "device_name": "DAC"}
            ) == {
                "manufacturer": "FiiO",
                "product_name": "K5 Pro",
                "software_version": expected_ver,
            }
            assert mgr._speaker_device_info(
                "sid-fallback", {"device_name": "My Speaker"}
            ) == {
                "manufacturer": "Bluadio",
                "product_name": "My Speaker",
                "software_version": expected_ver,
            }
            assert mgr._speaker_device_info(
                "sid-fallback", {"output_type": "HDMI"}
            ) == {
                "manufacturer": "Bluadio",
                "product_name": "Bluadio HDMI",
                "software_version": expected_ver,
            }
    finally:
        db.db.close()


@pytest.mark.asyncio
async def test_aiosendspin_transport_device_info_and_no_mac(tmp_path: Path) -> None:
    db = Database(tmp_path / "state.sqlite")
    try:
        captured: dict = {}

        class FakeClient:
            def __init__(self, *args, **kwargs) -> None:
                captured["device_info"] = kwargs.get("device_info")
                self.connected = True

            def add_stream_start_listener(self, cb) -> None:
                pass

            def add_stream_clear_listener(self, cb) -> None:
                pass

            def add_stream_end_listener(self, cb) -> None:
                pass

            def add_artwork_listener(self, cb) -> None:
                pass

            def add_audio_chunk_listener(self, cb) -> None:
                pass

            def add_group_update_listener(self, cb) -> None:
                pass

            def add_metadata_listener(self, cb) -> None:
                pass

            def add_controller_state_listener(self, cb) -> None:
                pass

            def add_server_command_listener(self, cb) -> None:
                pass

            def add_disconnect_listener(self, cb) -> None:
                pass

            async def connect(self, url, expected_server_id=None) -> None:
                pass

            async def disconnect(self) -> None:
                self.connected = False

        transport = AioSendspinTransport(db, state_dir=tmp_path)
        with patch("bluadio.sendspin_client.SendspinClient", FakeClient):
            await transport.connect(
                "sid-1",
                "cid-1",
                "Living Room",
                "ws://127.0.0.1:8927/sendspin",
                "srv-1",
                {},
                device_info={
                    "manufacturer": "한국 제조사 이름 " * 5,
                    "product_name": "거실 고음질 블루투스 스피커 " * 5,
                    "software_version": "0.19.1",
                },
            )
        info = captured["device_info"]
        assert info is not None
        assert len(info.manufacturer.encode("utf-8")) <= 64
        assert len(info.product_name.encode("utf-8")) <= 64
        assert info.software_version == "0.19.1"
        assert info.mac_address is None
        await transport.disconnect("sid-1")
    finally:
        db.db.close()
