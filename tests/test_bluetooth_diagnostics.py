import json
from types import SimpleNamespace

from bluadio import bluetooth_diagnostics as diagnostic
from bluadio.graph import Graph


async def test_doctor_anonymous_read_only_and_unavailable(monkeypatch):
    rec = SimpleNamespace(
        device_id="secret-device",
        adapter_id="secret-adapter",
        address="AA:BB:CC:DD:EE:FF",
        connected=True,
        capabilities=["avrcp", "audio_input"],
        enabled_features=["avrcp", "audio_input"],
        same_headset_switching=True,
    )
    manager = SimpleNamespace(
        _records={rec.device_id: rec},
        profile_backend=object(),
        audio_input_backend=object(),
        avrcp=SimpleNamespace(
            get_volume=lambda _: {
                "available": True,
                "raw_volume": 45,
                "volume_axis": "device",
            }
        ),
        profiles=SimpleNamespace(get=lambda _: SimpleNamespace(state="restore_failed")),
        audio_input=SimpleNamespace(
            device_status=lambda _: {"state": "idle", "session_id": "secret-session"}
        ),
    )
    radio = SimpleNamespace(
        paths={rec.adapter_id: "/secret/path"}, can_write_device_volume=lambda *_: True
    )
    monkeypatch.setattr(diagnostic.shutil, "which", lambda _: "/secret/path")
    calls = []

    async def graph():
        calls.append(1)
        return Graph()

    monkeypatch.setattr(diagnostic, "snapshot", graph)
    report = await diagnostic.bluetooth_diagnostics(manager, radio)
    assert calls == [1]
    assert report["graph_available"]
    row = report["devices"][0]
    assert (
        row["volume"]["transport_eligible"]
        and row["volume"]["observed_raw_volume"] == 45
    )
    assert (
        row["headset"]["recovery_required"] and row["headset"]["input_ready"] is False
    )
    encoded = json.dumps(report)
    for secret in ("secret", "AA:BB", "EE:FF", "/secret"):
        assert secret not in encoded

    async def unavailable():
        raise RuntimeError("secret-error")

    monkeypatch.setattr(diagnostic, "snapshot", unavailable)
    report = await diagnostic.bluetooth_diagnostics(manager, radio)
    assert not report["graph_available"]
    assert report["devices"][0]["headset"]["input_ready"] is None
    assert "secret" not in json.dumps(report)


async def test_doctor_bounds_devices(monkeypatch):
    monkeypatch.setattr(diagnostic.shutil, "which", lambda _: None)
    rec = SimpleNamespace(
        device_id="private",
        adapter_id="private",
        address="private",
        connected=False,
        capabilities=[],
        enabled_features=[],
        same_headset_switching=False,
    )
    manager = SimpleNamespace(
        _records={str(i): rec for i in range(70)},
        profile_backend=None,
        audio_input_backend=None,
        avrcp=SimpleNamespace(get_volume=lambda _: {}),
        profiles=SimpleNamespace(get=lambda _: SimpleNamespace(state="idle")),
        audio_input=SimpleNamespace(device_status=lambda _: {"state": "idle"}),
    )
    result = await diagnostic.bluetooth_diagnostics(manager, None)
    assert result["device_count"] == 70
    assert result["devices_truncated"] is True
    assert len(result["devices"]) == 64
    assert result["devices"][0]["headset"]["recovery_hint"] is None
    manager.profiles.get = lambda _: SimpleNamespace(state="restore_failed")
    report = await diagnostic.bluetooth_diagnostics(manager, None)
    assert "original headset" in report["devices"][0]["headset"]["recovery_hint"]
    assert "private" not in json.dumps(report)
