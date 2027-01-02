"""Contract, state machine, preemption, and privacy tests for Sendspin (S-SS1..S-SS4)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from uuid import uuid4

import pytest

from bluadio.api import Control
from bluadio.ledger import Fault
from bluadio.runtime import Database, Runtime, Session
from bluadio.scans import device_key
from bluadio.sendspin import validate_server_url
from bluadio.sendspin_audio import scale_pcm

ADAPTER = "adapter-demo"
ADDRESS = "12:34:56:78:90:AB"
KEY = device_key(b"\x01" * 32, ADDRESS)
CONTROLLER = "00000000-0000-4000-8000-000000000002"
SID = "00000000-0000-4000-8000-000000000003"
ROUTE = "00000000-0000-4000-8000-000000000004"


class FakeRadio:
    def __init__(self) -> None:
        self.linked_state = True
        self.disconnected: list[tuple[str, str]] = []
        self.removed: list[tuple[str, str]] = []

    async def adapters(self) -> list[dict]:
        return [
            {
                "adapter_id": ADAPTER,
                "available": True,
                "transport": "onboard",
                "capacity": 1,
                "name": "Demo adapter",
            }
        ]

    async def power(self, _a: str) -> None:
        pass

    async def bonded(self) -> list[tuple[str, str, str, bool]]:
        return []

    def linked(self, _a: str, _addr: str) -> bool | None:
        return self.linked_state

    async def scan(self, _a: str, _obs: object) -> None:
        await asyncio.Event().wait()

    async def pair(self, _a: str, _addr: str, _valid: object) -> bool:
        return True

    async def connect(self, _a: str, _addr: str, _valid: object) -> None:
        self.linked_state = True

    async def disconnect(self, a: str, addr: str) -> bool:
        self.disconnected.append((a, addr))
        self.linked_state = False
        return True

    async def remove(self, a: str, addr: str) -> None:
        self.removed.append((a, addr))

    async def close(self) -> None:
        pass


class FakeAudio:
    def __init__(self) -> None:
        self.stopped: list[str] = []
        self.overlays: dict = {}

    async def command(
        self, sid: str, a: str, addr: str, cmd: str, args: dict, valid, report
    ) -> dict:
        if cmd == "play_url":
            return {
                "playback": "playing",
                "volume": args.get("volume", 0.5),
                "muted": False,
            }
        if cmd == "pause":
            return {"playback": "paused"}
        return {}

    def progress(self, _sid: str) -> dict:
        return {}

    async def stop(self, sid: str) -> None:
        self.stopped.append(sid)


class FakeSendspinOutput:
    def __init__(self) -> None:
        self.started = False
        self.stopped = False
        self.chunks: list[bytes] = []
        self.volume = 0.5
        self.muted = False
        self.delay_ms = 50.0
        self.finished = False
        self.rates: list[int] = []
        self.confirm_stop = True

    async def start(
        self, _adapter: str, _address: str, _fmt: dict, *, valid, on_error
    ) -> None:
        assert valid()
        self.rates.append(_fmt["sample_rate"])
        self.chunks.clear()
        self.started = True
        self.stopped = False

    async def write_pcm(self, data: bytes) -> None:
        self.chunks.append(data)

    def set_volume(self, volume: float) -> float:
        self.volume = volume
        return self.volume

    def set_mute(self, muted: bool) -> bool:
        self.muted = muted
        return self.muted

    async def finish(self) -> None:
        self.finished = True

    async def clear(self) -> None:
        self.chunks.clear()

    async def stop(self) -> bool:
        self.started = False
        self.stopped = True
        return self.confirm_stop

    def is_running(self) -> bool:
        return self.started and not self.stopped

    def output_delay_ms(self) -> float:
        return self.delay_ms


class FakeSendspinTransport:
    def __init__(self) -> None:
        self.connected: dict[str, dict] = {}
        self.callbacks: dict[str, dict] = {}
        self.paired: dict[str, bool] = {}
        self.states: list[tuple[str, bool, int, bool]] = []
        self.group_commands: list[tuple[str, str, dict]] = []
        self.now_val_us = 1_000_000
        self.synced = True
        self.reject_connect = False
        self.discovered: list[dict] = []
        self.probe_result: dict | None = None
        self.probe_error: Exception | None = None
        self.pairing_result: dict = {
            "status": "token",
            "token": "SP:0DEMO",
            "expires_in": 300,
        }

    async def discover_servers(self) -> list[dict]:
        return list(self.discovered)

    async def probe_server(self, url: str) -> dict:
        if self.probe_error is not None:
            raise self.probe_error
        if self.probe_result is not None:
            return dict(self.probe_result)
        return {"server_id": "probed-server", "url": url, "name": "Music Assistant"}

    def connected_server(self, speaker_id: str) -> tuple[str, str] | None:
        rec = self.connected.get(speaker_id)
        if not rec:
            return None
        return (rec["server_url"], rec["server_id"])

    async def pairing(self, _speaker_id: str, _action: str, _request_id: str) -> dict:
        return dict(self.pairing_result)

    async def connect(
        self,
        speaker_id: str,
        client_id: str,
        client_name: str,
        server_url: str,
        server_id: str,
        callbacks: dict,
    ) -> None:
        if self.reject_connect:
            raise RuntimeError("unapproved server")
        self.connected[speaker_id] = {
            "client_id": client_id,
            "client_name": client_name,
            "server_url": server_url,
            "server_id": server_id,
        }
        self.callbacks[speaker_id] = callbacks

    async def send_player_state(
        self, speaker_id: str, *, available: bool, volume: int, muted: bool
    ) -> None:
        self.states.append((speaker_id, available, volume, muted))

    async def send_group_command(
        self, speaker_id: str, command: str, **kwargs: object
    ) -> None:
        self.group_commands.append((speaker_id, command, dict(kwargs)))

    def compute_play_time_us(
        self, _speaker_id: str, server_timestamp_us: int
    ) -> int | None:
        return server_timestamp_us if self.synced else None

    def now_us(self, _speaker_id: str) -> int:
        return self.now_val_us

    def is_time_synchronized(self, _speaker_id: str) -> bool:
        return self.synced

    def is_connected(self, speaker_id: str) -> bool:
        return speaker_id in self.connected

    def is_paired(self, speaker_id: str) -> bool | None:
        if speaker_id not in self.connected:
            return None
        return self.paired.get(speaker_id)

    def protocol_client_id(self, speaker_id: str) -> str | None:
        return f"peer-{speaker_id}" if speaker_id in self.connected else None

    async def disconnect(self, speaker_id: str) -> None:
        self.connected.pop(speaker_id, None)


def _seed_route(db: Database, *, keep_connected: bool = True) -> None:
    body = {
        "adapter_id": ADAPTER,
        "device_key": KEY,
        "speaker_id": SID,
        "route_id": ROUTE,
        "bond_state": "paired",
        "name_revision": 1,
        "device_name": "Living Room",
        "display_name": "Living Room",
        "name": "Living Room",
        "connection": "connected",
        "keep_connected": keep_connected,
        "playback": "idle",
        "volume": 0.5,
        "muted": False,
        "error_code": None,
        "lease_id": None,
        "generation": None,
        "command_seq": None,
    }
    with db.db:
        db.db.execute(
            "INSERT INTO routes VALUES(?,?,?,?,1)",
            (SID, KEY, json.dumps(body), ADDRESS),
        )


def _make_control(
    tmp_path: Path, *, keep_connected: bool = True, enrolled: bool = True
):
    now = [100.0]
    db = Database(tmp_path / "sendspin.sqlite")
    _seed_route(db, keep_connected=keep_connected)
    radio = FakeRadio()
    audio = FakeAudio()
    transport = FakeSendspinTransport()
    outputs: list[FakeSendspinOutput] = []

    def make_output() -> FakeSendspinOutput:
        out = FakeSendspinOutput()
        outputs.append(out)
        return out

    ctrl = Control(
        Runtime(
            db,
            lambda: now[0],
            radio,
            audio,
            sendspin_transport=transport,
            sendspin_audio=make_output,
        )
    )
    if enrolled:
        ctrl.persist(
            Session(
                "00000000-0000-4000-8000-000000000009",
                b"secret",
                "token-hash",
                [],
                True,
            )
        )
    return ctrl, db, radio, audio, transport, outputs, now


async def test_v1_sendspin_fixture_valid():
    data = json.loads(Path("tests/fixtures/v1.json").read_text())
    ss = data["sendspin"]
    assert "GET /v1/sendspin/config" in ss["http"]
    assert "POST /v1/leases/{lease_id}/handoff" in ss["http"]
    assert ss["events"][0]["type"] == "sendspin.snapshot"
    assert ss["events"][0]["sequence"] == 1
    assert any(
        e["response"]["error_code"] == "preemption_blocked" for e in ss["errors"]
    )
    assert (
        validate_server_url("ws://ma.local:8927/sendspin")
        == "ws://ma.local:8927/sendspin"
    )
    with pytest.raises(Fault):
        validate_server_url("http://ma.local:8927/sendspin")
    with pytest.raises(Fault):
        validate_server_url("ws://user:pass@ma.local/sendspin")


async def test_scale_pcm_volume_and_mute():
    raw = b"\x00\x40\x00\xc0"  # +16384, -16384
    assert scale_pcm(raw, 16, 0.5, True) == b"\x00\x00\x00\x00"
    assert scale_pcm(raw, 16, 1.0, False) == raw
    half = scale_pcm(raw, 16, 0.5, False)
    assert half != raw and half != b"\x00\x00\x00\x00"


async def test_default_off_and_idle_zero_leases(tmp_path):
    ctrl, db, _radio, _audio, transport, _outputs, _now = _make_control(tmp_path)
    assert ctrl.sendspin is not None
    assert "sendspin" in ctrl.state()["capabilities"]
    assert "sendspin_local_announce" not in ctrl.state()["capabilities"]
    cfg = ctrl.sendspin.public_config()
    assert cfg["enabled"] is False
    assert cfg["server"] is None
    assert ctrl.proxy.book.live() == []
    # Persistent opaque UUID client_id (never MAC address).
    cid1 = db.sendspin_client_id(SID)
    cid2 = db.sendspin_client_id(SID)
    assert cid1 == cid2 and ADDRESS.lower() not in cid1.lower()
    # Enabling without approved server is rejected.
    with pytest.raises(Fault) as exc:
        await ctrl.sendspin.apply_config({"enabled": True, "speakers": {}})
    assert exc.value.code == "sendspin_unapproved"
    # Enabling with approved server connects idly with ZERO playback leases.
    await ctrl.proxy.refresh()
    res = await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "server": {"url": "ws://ma.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": False,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )
    assert "url" not in (res.get("server") or {})  # Never leak server URL.
    assert SID in transport.connected
    assert ctrl.proxy.book.live() == []
    await ctrl.sendspin.stop()
    db.db.close()


@pytest.mark.parametrize(
    "ending",
    ["natural", "clock_lost", "restart", "frozen", "future", "pause", "stop_first"],
)
async def test_idle_sendspin_start_volume_echo_and_group_block(
    tmp_path, ending, monkeypatch
):
    ctrl, db, _radio, _audio, transport, outputs, _now = _make_control(tmp_path)
    assert ctrl.sendspin is not None and ctrl.proxy is not None
    await ctrl.proxy.refresh()
    ctrl.sendspin._has_subscribers = lambda: True  # Simulate active HA WS subscriber.
    await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "server": {"url": "ws://ma.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": False,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )
    cbs = transport.callbacks[SID]
    # Insufficient lead time is rejected before creating pending_request.
    cbs["stream_start"](
        {"codec": "pcm", "sample_rate": 48000, "channels": 2, "bit_depth": 16}
    )
    transport.now_val_us = 1_000_000
    cbs["audio_chunk"](
        1_100_000,
        b"\x01\x00" * 10,
        {"sample_rate": 48000, "channels": 2, "bit_depth": 16},
    )
    assert ctrl.sendspin.state()["speakers"][0]["pending_request"] is None
    assert (
        ctrl.sendspin.state()["speakers"][0]["failure_reason"]
        == "sendspin_lead_time_insufficient"
    )

    fmt = {"sample_rate": 48000, "channels": 2, "bit_depth": 16}
    # A second stream before the rejected start is reported cannot acquire.
    cbs["stream_start"](fmt)
    cbs["audio_chunk"](2_000_000, b"N" * 16, fmt)
    assert ctrl.sendspin.state()["speakers"][0]["pending_request"] is None
    ctrl.sendspin.tick()
    await asyncio.sleep(0.01)
    assert transport.states[-1][1] is False
    cbs["stream_start"](fmt)
    cbs["audio_chunk"](86_400_000_000, b"F" * 16, fmt)
    assert ctrl.sendspin.state()["speakers"][0]["pending_request"] is None
    assert ctrl.sendspin.state()["speakers"][0]["failure_reason"] == "buffer_overflow"

    ctrl.sendspin.tick()
    await asyncio.sleep(0.01)
    # Valid lead time produces pending_request without acquiring lease yet.
    cbs["stream_start"](
        {"codec": "pcm", "sample_rate": 48000, "channels": 2, "bit_depth": 16}
    )
    cbs["audio_chunk"](
        2_000_000,
        b"\x01\x00" * 16,
        {"sample_rate": 48000, "channels": 2, "bit_depth": 16},
    )
    pending = ctrl.sendspin.state()["speakers"][0]["pending_request"]
    assert pending is not None and ctrl.proxy.book.live() == []

    # Acquire Sendspin playback lease.
    lease = ctrl.proxy.acquire(
        {
            "controller_id": CONTROLLER,
            "bridge_id": db.identity(),
            "speaker_id": SID,
            "device_key": KEY,
            "adapter_id": ADAPTER,
            "lease_id": str(uuid4()),
            "generation": 10,
            "purpose": "playback",
            "route_id": ROUTE,
            "request_id": str(uuid4()),
            "source": "sendspin",
            "source_request_id": pending["request_id"],
        },
        CONTROLLER,
    )
    assert lease["source"] == "sendspin"
    await asyncio.sleep(0.05)
    assert outputs and outputs[0].is_running()
    assert outputs[0].chunks == []
    transport.now_val_us = 1_950_000
    # Reaching the target at the wait limit still permits this frame.
    with monkeypatch.context() as boundary:
        boundary.setattr("bluadio.sendspin.MAX_CLOCK_WAIT_S", 0)
        await asyncio.sleep(0.08)
    assert outputs[0].chunks == [b"\x01\x00" * 16]

    # In-place format change during active playback does NOT trigger preemption.
    cbs["stream_start"](
        {"codec": "pcm", "sample_rate": 44100, "channels": 2, "bit_depth": 16}
    )
    assert ctrl.sendspin.state()["speakers"][0]["pending_request"] is None

    # TTS / announce is rejected on Sendspin lease.
    with pytest.raises(Fault) as exc:
        ctrl.proxy.command(
            SID,
            {
                "lease_id": lease["lease_id"],
                "generation": 10,
                "request_id": str(uuid4()),
                "command_seq": 1,
                "command": "announce",
                "args": {"url": "https://ha.example/tts.mp3"},
            },
        )
    assert exc.value.code == "source_mismatch"

    # Individual volume suppresses echo back from server.
    res = await ctrl.sendspin.command(SID, {"command": "volume_set", "volume": 0.3})
    assert res["volume"] == 0.3
    events_before = ctrl.sendspin._seq
    cbs["server_command"]({"command": "volume", "volume": 30})
    assert ctrl.sendspin._seq == events_before  # Suppressed echo!

    # Group commands forward regardless of group_scope once controller is active
    # and the command is listed in supported_commands.
    cbs["group_update"](
        {"group_id": "g1", "group_scope": "group", "playback_state": "playing"}
    )
    pause = {
        "command": "pause",
        "lease_id": lease["lease_id"],
        "generation": lease["generation"],
        "group_id": "g1",
        "connection_epoch": ctrl.sendspin._session(SID).connection_epoch,
    }
    cbs["controller_state"]({"active": False, "supported_commands": ["pause"]})
    with pytest.raises(Fault) as exc:
        await ctrl.sendspin.command(SID, pause)
    assert exc.value.code == "unsupported_feature"

    cbs["controller_state"]({"active": True, "supported_commands": ["play"]})
    with pytest.raises(Fault) as exc:
        await ctrl.sendspin.command(SID, pause)
    assert exc.value.code == "unsupported_feature"

    cbs["controller_state"]({"active": True, "supported_commands": ["pause"]})
    for stale in (
        {"group_id": "other"},
        {"connection_epoch": "old"},
        {"generation": 99},
        {"lease_id": "old"},
    ):
        with pytest.raises(Fault) as exc:
            await ctrl.sendspin.command(SID, {**pause, **stale})
        assert exc.value.code == "source_mismatch"
    await ctrl.sendspin.command(SID, pause)
    assert transport.group_commands == [(SID, "pause", {})]

    cbs["group_update"](
        {"group_id": "g1", "group_scope": "single", "playback_state": "playing"}
    )

    # A future tail remains scheduled after stream/end. Reject late arrivals.
    fmt = {"sample_rate": 44100, "channels": 2, "bit_depth": 16}
    cbs["audio_chunk"](2_500_000, b"Z" * 16, {**fmt, "sample_rate": 48000})
    if ending == "future":
        cbs["audio_chunk"](86_400_000_000, b"F" * 16, fmt)
        cbs["stream_end"](["player"])
        await asyncio.sleep(0.05)
        assert not ctrl.proxy.book.live()
        assert ctrl.sendspin._sessions[SID].failure_reason == "buffer_overflow"
        await ctrl.sendspin.stop()
        db.db.close()
        return
    cbs["audio_chunk"](2_500_000, b"T" * 16, fmt)
    stopped = {"group_id": "g1", "group_scope": "single", "playback_state": "stopped"}
    if ending == "stop_first":
        cbs["group_update"](stopped)
        assert ctrl.proxy.book.live()
    cbs["stream_end"](["player"])
    if ending in ("pause", "stop_first"):
        if ending == "pause":
            cbs["group_update"](stopped)
        await asyncio.sleep(0.05)
        assert not ctrl.proxy.book.live() and outputs[0].stopped
        assert not outputs[0].finished and b"T" * 16 not in outputs[0].chunks
        await ctrl.sendspin.stop()
        db.db.close()
        return
    cbs["audio_chunk"](2_510_000, b"X" * 16, fmt)
    await asyncio.sleep(0.02)
    assert ctrl.proxy.book.live() and not outputs[0].finished
    if ending in ("clock_lost", "frozen"):
        if ending == "frozen":
            monkeypatch.setattr("bluadio.sendspin.MAX_CLOCK_WAIT_S", 0.04)
        else:
            transport.synced = False
        await asyncio.sleep(0.1)
        assert not ctrl.proxy.book.live()
        assert not outputs[0].chunks and not outputs[0].finished
        assert (
            ctrl.sendspin._sessions[SID].failure_reason
            == "sendspin_lead_time_insufficient"
        )
        await ctrl.sendspin.stop()
        db.db.close()
        return
    if ending == "restart":
        draining = asyncio.Event()

        async def wait_for_exit():
            draining.set()
            await asyncio.Event().wait()

        outputs[0].finish = wait_for_exit
        transport.now_val_us = 2_450_000
        await asyncio.wait_for(draining.wait(), 1)
        cbs["stream_start"]({**fmt, "sample_rate": 48000})
        cbs["audio_chunk"](2_500_000, b"N" * 16, {**fmt, "sample_rate": 48000})
        await asyncio.sleep(0.05)
        assert outputs[0].rates == [48000, 44100, 48000]
        assert outputs[0].chunks == [b"N" * 16]
        assert ctrl.proxy.book.live()[0]["lease_id"] == lease["lease_id"]
        await ctrl.sendspin.stop()
        db.db.close()
        return
    transport.now_val_us = 2_450_000
    await asyncio.sleep(0.09)
    assert outputs[0].chunks == [b"T" * 16]
    assert outputs[0].finished
    assert outputs[0].rates == [48000, 44100]
    assert ctrl.proxy.book.live() == []
    assert outputs[0].stopped
    # Cross-arriving chunk after draining produces zero output.
    before_chunks = len(outputs[0].chunks)
    cbs["audio_chunk"](
        2_500_000,
        b"\x02\x00" * 16,
        {"sample_rate": 44100, "channels": 2, "bit_depth": 16},
    )
    assert len(outputs[0].chunks) == before_chunks

    await ctrl.sendspin.stop()
    db.db.close()


async def test_handoff_protection_and_keep_connected(tmp_path):
    ctrl, db, _radio, _audio, transport, _outputs, _now = _make_control(
        tmp_path, keep_connected=False
    )
    assert ctrl.sendspin is not None and ctrl.proxy is not None
    await ctrl.proxy.refresh()
    ctrl.sendspin._has_subscribers = lambda: True
    await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "server": {"url": "ws://ma.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": True,
                    "allow_sendspin_preempt_ha": True,
                }
            },
        }
    )
    # Start mpv lease.
    lease = ctrl.proxy.acquire(
        {
            "controller_id": CONTROLLER,
            "bridge_id": db.identity(),
            "speaker_id": SID,
            "device_key": KEY,
            "adapter_id": ADAPTER,
            "lease_id": str(uuid4()),
            "generation": 10,
            "purpose": "playback",
            "route_id": ROUTE,
            "request_id": str(uuid4()),
        },
        CONTROLLER,
    )
    ctrl.proxy.speakers[SID] = {"connection": "connected", "playback": "playing"}
    # keep_connected=False blocks handoff even with preemption opted in!
    with pytest.raises(Fault) as exc:
        await ctrl.proxy.handoff(
            lease["lease_id"],
            {
                "request_id": str(uuid4()),
                "controller_id": CONTROLLER,
                "device_key": KEY,
                "generation": 10,
                "target_source": "sendspin",
                "target_request_id": str(uuid4()),
            },
            CONTROLLER,
        )
    assert exc.value.code == "preemption_blocked"
    assert ctrl.proxy.book.valid(lease["lease_id"])

    # Enable keep_connected and confirm paused playback is still protected.
    route_body = json.loads(
        db.db.execute("SELECT body FROM routes WHERE sid=?", (SID,)).fetchone()[0]
    )
    route_body["keep_connected"] = True
    with db.db:
        db.db.execute(
            "UPDATE routes SET body=? WHERE sid=?", (json.dumps(route_body), SID)
        )
    ctrl.proxy.speakers[SID] = {"connection": "connected", "playback": "paused"}
    with pytest.raises(Fault) as exc:
        await ctrl.proxy.handoff(
            lease["lease_id"],
            {
                "request_id": str(uuid4()),
                "controller_id": CONTROLLER,
                "device_key": KEY,
                "generation": 10,
                "target_source": "sendspin",
                "target_request_id": str(uuid4()),
            },
            CONTROLLER,
        )
    assert exc.value.code == "preemption_blocked"

    # Active playing + single group scope + valid Sendspin start request succeeds.
    ctrl.proxy.speakers[SID] = {"connection": "connected", "playback": "playing"}
    cbs = transport.callbacks[SID]
    cbs["group_update"](
        {"group_id": "g1", "group_scope": "single", "playback_state": "playing"}
    )
    cbs["stream_start"](
        {"codec": "pcm", "sample_rate": 48000, "channels": 2, "bit_depth": 16}
    )
    transport.now_val_us = 1_000_000
    cbs["audio_chunk"](
        2_500_000,
        b"\x01\x00" * 16,
        {"sample_rate": 48000, "channels": 2, "bit_depth": 16},
    )
    pending = ctrl.sendspin.state()["speakers"][0]["pending_request"]
    assert pending is not None and pending["preempting"] is True

    req_id = str(uuid4())
    result = await ctrl.proxy.handoff(
        lease["lease_id"],
        {
            "request_id": req_id,
            "controller_id": CONTROLLER,
            "device_key": KEY,
            "generation": 10,
            "target_source": "sendspin",
            "target_request_id": pending["request_id"],
        },
        CONTROLLER,
    )
    assert result["termination_confirmed"] is True
    assert result["link_preserved"] is True
    assert ctrl.proxy.book.live() == []
    # Idempotent replay returns same result.
    replay = await ctrl.proxy.handoff(
        lease["lease_id"],
        {
            "request_id": req_id,
            "controller_id": CONTROLLER,
            "device_key": KEY,
            "generation": 10,
            "target_source": "sendspin",
            "target_request_id": pending["request_id"],
        },
        CONTROLLER,
    )
    assert replay == result
    await ctrl.sendspin.stop()
    db.db.close()


def test_db_v7_to_v8_migration_preserves_existing_data(tmp_path):
    import sqlite3

    path = tmp_path / "v7.sqlite"
    db = sqlite3.connect(path)
    with db:
        db.execute(
            "CREATE TABLE identity (id INTEGER PRIMARY KEY CHECK(id=1), bridge_id TEXT UNIQUE NOT NULL, fingerprint TEXT, enabled INTEGER NOT NULL DEFAULT 1, owner_hash TEXT)"
        )
        db.execute("INSERT INTO identity VALUES(1, ?, NULL, 1, NULL)", (str(uuid4()),))
        db.execute(
            "CREATE TABLE session(id INTEGER PRIMARY KEY CHECK(id=1),controller TEXT NOT NULL,secret BLOB NOT NULL,token_hash TEXT NOT NULL,origins TEXT NOT NULL,updates INTEGER NOT NULL DEFAULT 0)"
        )
        db.execute(
            "CREATE TABLE routes(sid TEXT PRIMARY KEY, device TEXT UNIQUE NOT NULL, body TEXT NOT NULL, address TEXT NOT NULL, owned INTEGER NOT NULL)"
        )
        db.execute(
            "CREATE TABLE removed(route TEXT PRIMARY KEY,sid TEXT NOT NULL,result TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE generations(device TEXT PRIMARY KEY, high INTEGER NOT NULL)"
        )
        db.execute(
            "CREATE TABLE operations(lid TEXT PRIMARY KEY, address TEXT NOT NULL, sequence INTEGER NOT NULL, rid TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE leases(id TEXT PRIMARY KEY, status TEXT NOT NULL,body TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE requests(id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, result TEXT NOT NULL, job TEXT UNIQUE)"
        )
        db.execute(
            "CREATE TABLE radio_pending(lid TEXT PRIMARY KEY, boot TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE ble_config(id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 0, body TEXT NOT NULL DEFAULT '{}')"
        )
        db.execute('INSERT INTO ble_config VALUES(1, 1, \'{"bt-a":{"role":"dual"}}\')')
        db.execute(
            "CREATE TABLE ble_bonds(adapter TEXT NOT NULL, address TEXT NOT NULL, PRIMARY KEY(adapter, address))"
        )
        db.execute(
            "CREATE TABLE devices(device_id TEXT PRIMARY KEY, device_key TEXT UNIQUE NOT NULL, adapter_id TEXT NOT NULL, address TEXT NOT NULL, speaker_id TEXT, owned INTEGER NOT NULL DEFAULT 0, config_revision INTEGER NOT NULL DEFAULT 1, body TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE device_removed(device_id TEXT PRIMARY KEY, result TEXT NOT NULL)"
        )
        db.execute(
            "CREATE TABLE device_requests(id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, result TEXT NOT NULL, job TEXT UNIQUE)"
        )
        db.execute("PRAGMA user_version=7")
    db.close()
    path.chmod(0o600)
    migrated = Database(path)
    try:
        assert migrated.db.execute("PRAGMA user_version").fetchone()[0] == 8
        assert migrated.ble_config() == (True, {"bt-a": {"role": "dual"}})
        assert migrated.sendspin_config() == (False, {})
        cid = migrated.sendspin_client_id(SID)
        assert cid and migrated.sendspin_client_id(SID) == cid
    finally:
        migrated.db.close()


async def test_prebuffer_overflow_expiry_and_unconfirmed_stop(tmp_path):
    ctrl, db, _radio, _audio, transport, outputs, now = _make_control(tmp_path)
    assert ctrl.sendspin is not None and ctrl.proxy is not None
    await ctrl.proxy.refresh()
    ctrl.sendspin._has_subscribers = lambda: True
    await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "server": {"url": "ws://ma.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": True,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )
    cbs = transport.callbacks[SID]
    # Pre-buffer overflow cancels pending request cleanly.
    cbs["stream_start"](
        {"codec": "pcm", "sample_rate": 48000, "channels": 2, "bit_depth": 16}
    )
    transport.now_val_us = 1_000_000
    cbs["audio_chunk"](
        2_000_000,
        b"\x00" * (4 * 1024 * 1024 + 1),
        {"sample_rate": 48000, "channels": 2, "bit_depth": 16},
    )
    assert ctrl.sendspin.state()["speakers"][0]["failure_reason"] == "buffer_overflow"
    assert ctrl.sendspin.state()["speakers"][0]["pending_request"] is None

    await ctrl.sendspin._push_availability(SID)
    assert transport.states[-1][1] is False

    # Approval deadline expiry via tick() rejects late lease acquire.
    cbs["stream_start"](
        {"codec": "pcm", "sample_rate": 48000, "channels": 2, "bit_depth": 16}
    )
    cbs["audio_chunk"](
        2_000_000,
        b"\x01\x00" * 16,
        {"sample_rate": 48000, "channels": 2, "bit_depth": 16},
    )
    pending = ctrl.sendspin.state()["speakers"][0]["pending_request"]
    assert pending is not None
    now[0] += 10.0
    ctrl.sendspin.tick()
    assert (
        ctrl.sendspin.state()["speakers"][0]["failure_reason"]
        == "sendspin_request_expired"
    )
    with pytest.raises(Fault) as exc:
        ctrl.proxy.acquire(
            {
                "controller_id": CONTROLLER,
                "bridge_id": db.identity(),
                "speaker_id": SID,
                "device_key": KEY,
                "adapter_id": ADAPTER,
                "lease_id": str(uuid4()),
                "generation": 10,
                "purpose": "playback",
                "route_id": ROUTE,
                "request_id": str(uuid4()),
                "source": "sendspin",
                "source_request_id": pending["request_id"],
            },
            CONTROLLER,
        )
    assert exc.value.code == "sendspin_request_expired"

    await ctrl.sendspin._push_availability(SID)
    assert transport.states[-1][1] is False

    # Unconfirmed stop leaves lease draining (never prematurely released).
    cbs["stream_start"](
        {"codec": "pcm", "sample_rate": 48000, "channels": 2, "bit_depth": 16}
    )
    cbs["audio_chunk"](
        2_000_000,
        b"\x01\x00" * 16,
        {"sample_rate": 48000, "channels": 2, "bit_depth": 16},
    )
    pending2 = ctrl.sendspin.state()["speakers"][0]["pending_request"]
    assert pending2 is not None
    lease = ctrl.proxy.acquire(
        {
            "controller_id": CONTROLLER,
            "bridge_id": db.identity(),
            "speaker_id": SID,
            "device_key": KEY,
            "adapter_id": ADAPTER,
            "lease_id": str(uuid4()),
            "generation": 11,
            "purpose": "playback",
            "route_id": ROUTE,
            "request_id": str(uuid4()),
            "source": "sendspin",
            "source_request_id": pending2["request_id"],
        },
        CONTROLLER,
    )
    await asyncio.sleep(0.05)
    outputs[-1].confirm_stop = False
    ctrl.proxy.release(lease)
    await asyncio.sleep(0.05)
    status = ctrl.proxy.book.get(lease["lease_id"])
    assert status["status"] == "draining"
    assert status["termination_confirmed"] is False
    # Allow cleanup for test teardown.
    outputs[-1].confirm_stop = True
    await ctrl.sendspin.stop()
    db.db.close()


async def test_request_conflict_and_protected_handoff_states(tmp_path):
    ctrl, db, _radio, audio, _transport, _outputs, _now = _make_control(tmp_path)
    assert ctrl.sendspin is not None and ctrl.proxy is not None
    await ctrl.proxy.refresh()
    ctrl.sendspin._has_subscribers = lambda: True
    await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "server": {"url": "ws://ma.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": True,
                    "allow_sendspin_preempt_ha": True,
                }
            },
        }
    )
    lease = ctrl.proxy.acquire(
        {
            "controller_id": CONTROLLER,
            "bridge_id": db.identity(),
            "speaker_id": SID,
            "device_key": KEY,
            "adapter_id": ADAPTER,
            "lease_id": str(uuid4()),
            "generation": 10,
            "purpose": "playback",
            "route_id": ROUTE,
            "request_id": str(uuid4()),
        },
        CONTROLLER,
    )
    ctrl.proxy.speakers[SID] = {"connection": "connected", "playback": "playing"}

    # Active announcement blocks handoff.
    audio.overlays[SID] = True
    with pytest.raises(Fault) as exc:
        await ctrl.proxy.handoff(
            lease["lease_id"],
            {
                "request_id": str(uuid4()),
                "controller_id": CONTROLLER,
                "device_key": KEY,
                "generation": 10,
                "target_source": "sendspin",
                "target_request_id": str(uuid4()),
            },
            CONTROLLER,
        )
    assert exc.value.code == "preemption_blocked"
    audio.overlays.clear()

    # Active audio input / call blocks handoff.
    ctrl.proxy.audio_input_busy = lambda s: s == SID
    with pytest.raises(Fault) as exc:
        await ctrl.proxy.handoff(
            lease["lease_id"],
            {
                "request_id": str(uuid4()),
                "controller_id": CONTROLLER,
                "device_key": KEY,
                "generation": 10,
                "target_source": "sendspin",
                "target_request_id": str(uuid4()),
            },
            CONTROLLER,
        )
    assert exc.value.code == "preemption_blocked"
    ctrl.proxy.audio_input_busy = None

    # Duplicate request_id with different body yields request_conflict.
    dup_rid = str(uuid4())
    with pytest.raises(Fault):
        ctrl.proxy.acquire(
            {
                "controller_id": CONTROLLER,
                "bridge_id": db.identity(),
                "speaker_id": SID,
                "device_key": KEY,
                "adapter_id": ADAPTER,
                "lease_id": str(uuid4()),
                "generation": 20,
                "purpose": "playback",
                "route_id": ROUTE,
                "request_id": dup_rid,
                "source": "sendspin",
                "source_request_id": str(uuid4()),
            },
            CONTROLLER,
        )
    with pytest.raises(Fault) as exc:
        ctrl.proxy.acquire(
            {
                "controller_id": CONTROLLER,
                "bridge_id": db.identity(),
                "speaker_id": SID,
                "device_key": KEY,
                "adapter_id": ADAPTER,
                "lease_id": str(uuid4()),
                "generation": 21,
                "purpose": "playback",
                "route_id": ROUTE,
                "request_id": dup_rid,
                "source": "sendspin",
                "source_request_id": str(uuid4()),
            },
            CONTROLLER,
        )
    assert exc.value.code in ("sendspin_request_expired", "request_conflict")
    await ctrl.sendspin.stop()
    db.db.close()


async def test_sendspin_http_and_ws_endpoints(tmp_path):
    import importlib.util

    from aiohttp import ClientSession
    from aiohttp.test_utils import TestServer

    spec = importlib.util.spec_from_file_location(
        "test_devices_ssl_helper", Path("tests/test_devices.py")
    )
    assert spec and spec.loader
    dev_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dev_mod)

    context, fingerprint = dev_mod._make_ssl(tmp_path)
    ctrl, db, _radio, _audio, transport, _outputs, _now = _make_control(
        tmp_path, enrolled=False
    )
    assert ctrl.proxy is not None
    await ctrl.proxy.refresh()
    server = TestServer(ctrl.app())
    await server.start_server(ssl=context)
    try:
        async with ClientSession() as http:
            enrollment, _ = await dev_mod._enroll(http, server, fingerprint, ctrl)
            headers = {"Authorization": f"Bearer {enrollment['token']}"}
            base = str(server.make_url("/")).rstrip("/")
            async with http.get(
                f"{base}/v1/sendspin/config", ssl=fingerprint, headers=headers
            ) as resp:
                assert resp.status == 200
                assert (await resp.json())["enabled"] is False
            async with http.get(
                f"{base}/v1/sendspin/state", ssl=fingerprint, headers=headers
            ) as resp:
                assert resp.status == 200
                assert (await resp.json())["enabled"] is False
            ws = await http.ws_connect(
                f"{base}/v1/sendspin/events", ssl=fingerprint, headers=headers
            )
            snap = await ws.receive_json()
            assert snap["type"] == "sendspin.snapshot"
            assert snap["sequence"] == 1
            async with http.put(
                f"{base}/v1/sendspin/config",
                ssl=fingerprint,
                headers=headers,
                json={
                    "enabled": True,
                    "server": {
                        "url": "ws://ma.local:8927/sendspin",
                        "server_id": "ma-1",
                    },
                    "speakers": {
                        SID: {
                            "enabled": True,
                            "route_id": ROUTE,
                            "allow_ha_preempt_sendspin": False,
                            "allow_sendspin_preempt_ha": False,
                        }
                    },
                },
            ) as resp:
                assert resp.status == 200
                data = await resp.json()
                assert data["enabled"] is True
                assert "url" not in data["server"]
            cbs = transport.callbacks[SID]
            assert ctrl.sendspin is not None
            ctrl.sendspin._has_subscribers = lambda: True
            cbs["stream_start"](
                {"codec": "pcm", "sample_rate": 48000, "channels": 2, "bit_depth": 16}
            )
            cbs["audio_chunk"](
                2_000_000,
                b"\x01\x00" * 16,
                {"sample_rate": 48000, "channels": 2, "bit_depth": 16},
            )
            pending = ctrl.sendspin.state()["speakers"][0]["pending_request"]
            assert pending is not None
            async with http.post(
                f"{base}/v1/sendspin/requests/{pending['request_id']}/reject",
                ssl=fingerprint,
                headers=headers,
                json={"reason": "user_busy"},
            ) as resp:
                assert resp.status == 200
                assert (await resp.json())["status"] == "rejected"
            await ws.close()
    finally:
        await server.close()
        db.db.close()


async def test_sendspin_discover_probe_and_token_pairing_endpoints(tmp_path):
    import importlib.util

    from aiohttp import ClientSession
    from aiohttp.test_utils import TestServer

    spec = importlib.util.spec_from_file_location(
        "test_devices_ssl_helper", Path("tests/test_devices.py")
    )
    assert spec and spec.loader
    dev_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dev_mod)

    context, fingerprint = dev_mod._make_ssl(tmp_path)
    ctrl, db, _radio, _audio, transport, _outputs, _now = _make_control(
        tmp_path, enrolled=False
    )
    assert ctrl.proxy is not None
    await ctrl.proxy.refresh()
    transport.discovered = [
        {
            "server_id": "ma-1",
            "url": "ws://192.0.2.10:8927/sendspin",
            "name": "Music Assistant",
            "host": "192.0.2.10",
            "port": 8927,
            "path": "/sendspin",
        },
        {
            "server_id": "bad",
            "url": "http://192.0.2.10:8927/sendspin",
            "name": "Ignored",
        },
    ]
    server = TestServer(ctrl.app())
    await server.start_server(ssl=context)
    try:
        async with ClientSession() as http:
            enrollment, _ = await dev_mod._enroll(http, server, fingerprint, ctrl)
            headers = {"Authorization": f"Bearer {enrollment['token']}"}
            base = str(server.make_url("/")).rstrip("/")
            assert "sendspin_discovery" in ctrl.state()["capabilities"]

            async with http.get(
                f"{base}/v1/sendspin/discover", ssl=fingerprint
            ) as unauth:
                assert unauth.status == 401
            async with http.post(
                f"{base}/v1/sendspin/probe",
                ssl=fingerprint,
                json={"url": "ws://192.0.2.10:8927/sendspin"},
            ) as unauth:
                assert unauth.status == 401

            async with http.get(
                f"{base}/v1/sendspin/discover", ssl=fingerprint, headers=headers
            ) as resp:
                assert resp.status == 200
                assert resp.headers.get("Cache-Control") == "no-store"
                data = await resp.json()
                assert data == {
                    "servers": [
                        {
                            "server_id": "ma-1",
                            "url": "ws://192.0.2.10:8927/sendspin",
                            "name": "Music Assistant",
                            "host": "192.0.2.10",
                            "port": 8927,
                            "path": "/sendspin",
                        }
                    ]
                }

            async with http.post(
                f"{base}/v1/sendspin/probe",
                ssl=fingerprint,
                headers=headers,
                json={"url": "http://bad.example/sendspin"},
            ) as bad:
                assert bad.status == 422

            async with http.post(
                f"{base}/v1/sendspin/probe",
                ssl=fingerprint,
                headers=headers,
                json={"url": "ws://192.0.2.10:8927/sendspin"},
            ) as resp:
                assert resp.status == 200
                assert resp.headers.get("Cache-Control") == "no-store"
                assert await resp.json() == {
                    "server_id": "probed-server",
                    "url": "ws://192.0.2.10:8927/sendspin",
                    "name": "Music Assistant",
                }

            transport.probe_error = RuntimeError("unreachable")
            async with http.post(
                f"{base}/v1/sendspin/probe",
                ssl=fingerprint,
                headers=headers,
                json={"url": "ws://192.0.2.10:8927/sendspin"},
            ) as fail:
                assert fail.status == 502
                assert (await fail.json())["error_code"] == "sendspin_probe_failed"

            rev = str(uuid4())
            async with http.put(
                f"{base}/v1/sendspin/config",
                ssl=fingerprint,
                headers=headers,
                json={
                    "enabled": True,
                    "config_revision": rev,
                    "server": {
                        "url": "ws://192.0.2.10:8927/sendspin",
                        "server_id": "ma-1",
                    },
                    "speakers": {
                        SID: {
                            "enabled": True,
                            "route_id": ROUTE,
                            "allow_ha_preempt_sendspin": False,
                            "allow_sendspin_preempt_ha": False,
                        }
                    },
                },
            ) as resp:
                assert resp.status == 200
            async with http.post(
                f"{base}/v1/sendspin/speakers/{SID}/pairing",
                ssl=fingerprint,
                headers=headers,
                json={
                    "route_id": ROUTE,
                    "server_id": "ma-1",
                    "config_revision": rev,
                    "request_id": str(uuid4()),
                    "action": "start",
                },
            ) as resp:
                assert resp.status == 200
                assert resp.headers.get("Cache-Control") == "no-store"
                assert await resp.json() == {
                    "status": "token",
                    "token": "SP:0DEMO",
                    "expires_in": 300,
                }
    finally:
        await server.close()
        db.db.close()


async def test_pipewire_output_stop_keeps_process_until_exit_confirmed(monkeypatch):
    from bluadio.sendspin_audio import PipeWireSendspinOutput

    class StuckProc:
        def __init__(self):
            self.returncode = None
            self.stdin = None
            self.killed = 0

        def kill(self):
            self.killed += 1

        async def wait(self):
            if self.returncode is None:
                await asyncio.Event().wait()
            return self.returncode

    monkeypatch.setattr("bluadio.sendspin_audio.EXIT_TIMEOUT_S", 0.02)
    out = PipeWireSendspinOutput()
    proc = StuckProc()
    out._process = proc  # type: ignore[assignment]
    out._closed = False
    # First stop times out -> MUST return False and retain proc handle.
    assert await out.stop() is False
    assert out._process is proc
    # Second stop while STILL alive -> MUST still return False (never false-positive True).
    assert await out.stop() is False
    # Once process actually exits -> confirms True and clears handle.
    proc.returncode = -9
    assert await out.stop() is True
    assert out._process is None


async def test_handoff_blocks_ambiguous_sendspin_playback_state(tmp_path):
    ctrl, db, _radio, _audio, transport, _outputs, _now = _make_control(tmp_path)
    assert ctrl.sendspin is not None and ctrl.proxy is not None
    await ctrl.proxy.refresh()
    ctrl.sendspin._has_subscribers = lambda: True
    await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "server": {"url": "ws://ma.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": True,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )
    cbs = transport.callbacks[SID]
    cbs["stream_start"](
        {"codec": "pcm", "sample_rate": 48000, "channels": 2, "bit_depth": 16}
    )
    cbs["audio_chunk"](
        2_000_000,
        b"\x01\x00" * 16,
        {"sample_rate": 48000, "channels": 2, "bit_depth": 16},
    )
    pending = ctrl.sendspin.state()["speakers"][0]["pending_request"]
    assert pending is not None
    lease = ctrl.proxy.acquire(
        {
            "controller_id": CONTROLLER,
            "bridge_id": db.identity(),
            "speaker_id": SID,
            "device_key": KEY,
            "adapter_id": ADAPTER,
            "lease_id": str(uuid4()),
            "generation": 10,
            "purpose": "playback",
            "route_id": ROUTE,
            "request_id": str(uuid4()),
            "source": "sendspin",
            "source_request_id": pending["request_id"],
        },
        CONTROLLER,
    )
    cbs["group_update"](
        {"group_id": "g1", "group_scope": "single", "playback_state": "stopped"}
    )
    with pytest.raises(Fault) as exc:
        await ctrl.proxy.handoff(
            lease["lease_id"],
            {
                "request_id": str(uuid4()),
                "controller_id": CONTROLLER,
                "device_key": KEY,
                "generation": 10,
                "target_source": "mpv",
            },
            CONTROLLER,
        )
    assert exc.value.code == "preemption_blocked"
    await ctrl.sendspin.stop()
    db.db.close()


def test_persistent_identity_is_random_not_derived_from_client_id(tmp_path):
    import hashlib

    from bluadio.sendspin_client import _persistent_identity

    db = Database(tmp_path / "id.sqlite")
    cid = db.sendspin_client_id(SID)
    ident1 = _persistent_identity(db, SID, cid)
    ident2 = _persistent_identity(db, SID, cid)
    assert ident1.peer_id == ident2.peer_id
    derived = hashlib.sha256(f"bluadio-sendspin:{cid}".encode()).hexdigest()
    assert db.sendspin_pairing(SID)["identity_seed"] != derived
    db.db.close()


async def test_stream_clear_active_full_and_partial(tmp_path):
    """S-R1: Active buffer handles partial/full stream/clear and generation change."""
    ctrl, db, _radio, _audio, transport, outputs, _now = _make_control(tmp_path)
    assert ctrl.sendspin is not None and ctrl.proxy is not None
    await ctrl.proxy.refresh()
    ctrl.sendspin._has_subscribers = lambda: True
    await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "server": {"url": "ws://ma.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": False,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )
    cbs = transport.callbacks[SID]
    cbs["stream_start"](
        {"codec": "pcm", "sample_rate": 48000, "channels": 2, "bit_depth": 16}
    )
    transport.now_val_us = 1_000_000
    cbs["audio_chunk"](
        2_000_000,
        b"\x01\x00" * 8,
        {"sample_rate": 48000, "channels": 2, "bit_depth": 16},
    )
    pending = ctrl.sendspin.state()["speakers"][0]["pending_request"]
    assert pending is not None
    gate = asyncio.Event()
    cleared_calls = [0]
    writing = asyncio.Event()
    replacement = asyncio.Event()

    class GatedOutput(FakeSendspinOutput):
        async def start(
            self, _adapter: str, _address: str, _fmt: dict, *, valid, on_error
        ) -> None:
            await gate.wait()
            await super().start(
                _adapter, _address, _fmt, valid=valid, on_error=on_error
            )

        async def write_pcm(self, data: bytes) -> None:
            await super().write_pcm(data)
            if data == b"A" * 16:
                writing.set()
                await asyncio.Event().wait()  # blocked drain
            else:
                assert self.chunks == [b"B" * 16]
                replacement.set()

        async def clear(self) -> None:
            cleared_calls[0] += 1
            await super().clear()

    ctrl.sendspin._output_factory = GatedOutput
    ctrl.proxy.acquire(
        {
            "controller_id": CONTROLLER,
            "bridge_id": db.identity(),
            "speaker_id": SID,
            "device_key": KEY,
            "adapter_id": ADAPTER,
            "lease_id": str(uuid4()),
            "generation": 10,
            "purpose": "playback",
            "route_id": ROUTE,
            "request_id": str(uuid4()),
            "source": "sendspin",
            "source_request_id": pending["request_id"],
        },
        CONTROLLER,
    )
    await asyncio.sleep(0)
    # Queue frames while output.start() is still pending (active state).
    fmt = {"sample_rate": 48000, "channels": 2, "bit_depth": 16}
    cbs["audio_chunk"](2_100_000, b"\x02\x00" * 8, fmt)
    cbs["audio_chunk"](2_200_000, b"\x03\x00" * 8, fmt)
    # Partial clear keeps < 2_100_000 (first frame) and removes >= 2_100_000.
    cbs["stream_clear"](2_100_000)
    sess = ctrl.sendspin._sessions[SID]
    assert [ts for _, ts, _ in sess.active_buffer] == [2_000_000]
    assert cleared_calls[0] == 0
    # Full clear drops everything and schedules serialized output.clear() on _play_loop.
    cbs["stream_clear"](None)
    assert len(sess.active_buffer) == 0
    assert sess.pending_output_clear_epoch == 1
    gate.set()
    await asyncio.sleep(0.05)
    assert cleared_calls[0] >= 1
    # Mid-playback stream/start advances generation, clears queue, and schedules output.clear().
    cbs["audio_chunk"](2_300_000, b"\x04\x00" * 8, fmt)
    assert len(sess.active_buffer) == 1
    old_gen = sess.stream_generation
    prev_clears = cleared_calls[0]
    cbs["stream_start"](fmt)
    assert sess.stream_generation == old_gen + 1
    assert len(sess.active_buffer) == 0
    await asyncio.sleep(0.05)
    assert cleared_calls[0] > prev_clears
    transport.now_val_us = 2_350_000
    before = cleared_calls[0]
    cbs["audio_chunk"](2_400_000, b"A" * 16, fmt)
    await asyncio.wait_for(writing.wait(), 1)
    cbs["stream_clear"](2_400_001)
    assert sess.pending_output_clear_epoch == sess.applied_output_clear_epoch
    cbs["stream_clear"](2_400_000)
    cbs["audio_chunk"](2_400_000, b"B" * 16, fmt)
    await asyncio.wait_for(replacement.wait(), 1)
    assert cleared_calls[0] == before + 1
    cbs["stream_clear"](2_400_000)
    assert sess.pending_output_clear_epoch > sess.applied_output_clear_epoch
    await ctrl.sendspin.stop()
    db.db.close()


async def test_active_buffer_overflow_and_stale_frame_drop(tmp_path):
    """S-R2: Active overflow reports error and releases lease; stale frames dropped."""
    ctrl, db, _radio, _audio, transport, _outputs, _now = _make_control(tmp_path)
    assert ctrl.sendspin is not None and ctrl.proxy is not None
    await ctrl.proxy.refresh()
    ctrl.sendspin._has_subscribers = lambda: True
    await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "server": {"url": "ws://ma.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": False,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )
    cbs = transport.callbacks[SID]
    fmt = {"codec": "pcm", "sample_rate": 48000, "channels": 2, "bit_depth": 16}
    cbs["stream_start"](fmt)
    transport.now_val_us = 1_000_000
    cbs["audio_chunk"](2_000_000, b"\x01\x00" * 8, fmt)
    pending = ctrl.sendspin.state()["speakers"][0]["pending_request"]
    assert pending is not None
    ctrl.proxy.acquire(
        {
            "controller_id": CONTROLLER,
            "bridge_id": db.identity(),
            "speaker_id": SID,
            "device_key": KEY,
            "adapter_id": ADAPTER,
            "lease_id": str(uuid4()),
            "generation": 10,
            "purpose": "playback",
            "route_id": ROUTE,
            "request_id": str(uuid4()),
            "source": "sendspin",
            "source_request_id": pending["request_id"],
        },
        CONTROLLER,
    )
    await asyncio.sleep(0.05)
    sess = ctrl.sendspin._sessions[SID]
    # Stale frame well behind clock is dropped explicitly (counted, not output).
    transport.now_val_us = 3_000_000
    cbs["audio_chunk"](2_000_000, b"\x02\x00" * 8, fmt)
    assert sess.dropped_late_frames >= 1
    metrics = ctrl.proxy.speaker(SID)["playback_metrics"]
    assert metrics["late_chunks"] == sess.dropped_late_frames
    assert metrics["buffer_ms"] == round(sess.active_buffer_bytes * 1000 / 192000)

    # Exceeding active buffer limit triggers buffer_overflow and releases lease.
    transport.now_val_us = 1_000_000
    cbs["audio_chunk"](2_000_000, b"\x00" * (4 * 1024 * 1024 + 1), fmt)
    await asyncio.sleep(0.05)
    assert sess.failure_reason == "buffer_overflow"
    assert sess.last_error and sess.last_error["code"] == "buffer_overflow"
    ctrl.sendspin._cancel_pending(sess, "sendspin_request_expired")
    assert sess.last_error["code"] == "sendspin_request_expired"
    assert ctrl.proxy.book.live() == []
    # Once approved, a disconnect has no pending request but still interrupts audio.
    sess.active_lease = {"lease_id": str(uuid4())}
    ctrl.sendspin._cancel_pending(sess, "server_disconnected")
    assert sess.last_error["code"] == "server_disconnected"
    sess.active_lease = None
    await ctrl.sendspin.stop()
    db.db.close()


async def test_mpv_to_sendspin_preemption_allows_unknown_and_group_scope(tmp_path):
    """mpv -> Sendspin preemption works regardless of group_scope when opted in."""
    ctrl, db, _radio, _audio, transport, _outputs, _now = _make_control(tmp_path)
    assert ctrl.sendspin is not None and ctrl.proxy is not None
    await ctrl.proxy.refresh()
    ctrl.sendspin._has_subscribers = lambda: True
    await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "server": {"url": "ws://ma.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": True,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )
    lease = ctrl.proxy.acquire(
        {
            "controller_id": CONTROLLER,
            "bridge_id": db.identity(),
            "speaker_id": SID,
            "device_key": KEY,
            "adapter_id": ADAPTER,
            "lease_id": str(uuid4()),
            "generation": 10,
            "purpose": "playback",
            "route_id": ROUTE,
            "request_id": str(uuid4()),
        },
        CONTROLLER,
    )
    ctrl.proxy.speakers[SID] = {"connection": "connected", "playback": "playing"}
    cbs = transport.callbacks[SID]
    fmt = {"codec": "pcm", "sample_rate": 48000, "channels": 2, "bit_depth": 16}

    # Opt-in disabled still blocks preemption.
    assert not ctrl.sendspin.state()["speakers"][0]["available"]
    cbs["stream_start"](fmt)
    transport.now_val_us = 1_000_000
    cbs["audio_chunk"](2_500_000, b"\x01\x00" * 16, fmt)
    assert ctrl.sendspin.state()["speakers"][0]["pending_request"] is None
    assert (
        ctrl.sendspin.state()["speakers"][0]["failure_reason"] == "preemption_blocked"
    )
    with pytest.raises(Fault) as exc:
        await ctrl.proxy.handoff(
            lease["lease_id"],
            {
                "request_id": str(uuid4()),
                "controller_id": CONTROLLER,
                "device_key": KEY,
                "generation": 10,
                "target_source": "sendspin",
                "target_request_id": str(uuid4()),
            },
            CONTROLLER,
        )
    assert exc.value.code == "preemption_blocked"
    await ctrl.sendspin._push_availability(SID)

    # Enable opt-in + keep_connected: unknown scope allows preemption request.
    route_body = json.loads(
        db.db.execute("SELECT body FROM routes WHERE sid=?", (SID,)).fetchone()[0]
    )
    route_body["keep_connected"] = True
    with db.db:
        db.db.execute(
            "UPDATE routes SET body=? WHERE sid=?", (json.dumps(route_body), SID)
        )
    await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "server": {"url": "ws://ma.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": True,
                    "allow_sendspin_preempt_ha": True,
                }
            },
        }
    )
    assert ctrl.sendspin.state()["speakers"][0]["available"]
    cbs["stream_start"](fmt)
    cbs["audio_chunk"](2_500_000, b"\x01\x00" * 16, fmt)
    pending_unknown = ctrl.sendspin.state()["speakers"][0]["pending_request"]
    assert pending_unknown is not None and pending_unknown["preempting"] is True

    # Group scope also allows preemption request and handoff when keep_connected=True.
    cbs["group_update"](
        {"group_id": "g1", "group_scope": "group", "playback_state": "playing"}
    )
    assert ctrl.sendspin.state()["speakers"][0]["available"]
    cbs["stream_start"](fmt)
    cbs["audio_chunk"](2_500_000, b"\x01\x00" * 16, fmt)
    pending = ctrl.sendspin.state()["speakers"][0]["pending_request"]
    assert pending is not None and pending["group_scope"] == "group"
    handoff = await ctrl.proxy.handoff(
        lease["lease_id"],
        {
            "request_id": str(uuid4()),
            "controller_id": CONTROLLER,
            "device_key": KEY,
            "generation": 10,
            "target_source": "sendspin",
            "target_request_id": pending["request_id"],
        },
        CONTROLLER,
    )
    assert handoff["termination_confirmed"] is True
    await ctrl.sendspin.stop()
    db.db.close()


async def test_first_frame_deadline_rechecked_after_output_start(tmp_path):
    """S-R4: Late first frame after PipeWire link verify writes zero PCM and releases."""
    ctrl, db, _radio, _audio, transport, _outputs, _now = _make_control(tmp_path)
    assert ctrl.sendspin is not None and ctrl.proxy is not None
    await ctrl.proxy.refresh()
    ctrl.sendspin._has_subscribers = lambda: True
    await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "server": {"url": "ws://ma.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": False,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )
    created: list[FakeSendspinOutput] = []

    class SlowLinkOutput(FakeSendspinOutput):
        async def start(
            self, _adapter: str, _address: str, _fmt: dict, *, valid, on_error
        ) -> None:
            await super().start(
                _adapter, _address, _fmt, valid=valid, on_error=on_error
            )
            # Simulate PipeWire link verification exceeding the first-frame budget.
            transport.now_val_us = 2_500_000

    def make_slow() -> FakeSendspinOutput:
        out = SlowLinkOutput()
        created.append(out)
        return out

    ctrl.sendspin._output_factory = make_slow
    cbs = transport.callbacks[SID]
    fmt = {"codec": "pcm", "sample_rate": 48000, "channels": 2, "bit_depth": 16}
    cbs["stream_start"](fmt)
    transport.now_val_us = 1_000_000
    cbs["audio_chunk"](2_000_000, b"\x01\x00" * 16, fmt)
    pending = ctrl.sendspin.state()["speakers"][0]["pending_request"]
    assert pending is not None
    ctrl.proxy.acquire(
        {
            "controller_id": CONTROLLER,
            "bridge_id": db.identity(),
            "speaker_id": SID,
            "device_key": KEY,
            "adapter_id": ADAPTER,
            "lease_id": str(uuid4()),
            "generation": 10,
            "purpose": "playback",
            "route_id": ROUTE,
            "request_id": str(uuid4()),
            "source": "sendspin",
            "source_request_id": pending["request_id"],
        },
        CONTROLLER,
    )
    await asyncio.sleep(0.05)
    assert created and created[0].chunks == []
    assert (
        ctrl.sendspin.state()["speakers"][0]["failure_reason"]
        == "sendspin_lead_time_insufficient"
    )
    assert ctrl.proxy.book.live() == []
    await ctrl.sendspin.stop()
    db.db.close()


async def test_aiosendspin_client_negotiates_volume_mute_and_lead_time(
    tmp_path, monkeypatch
):
    """S-R4 & S-R5: Real SendspinClient declares volume/mute and safe lead time."""
    from bluadio.sendspin_client import (
        CLIENT_MIN_BUFFER_MS,
        CLIENT_REQUIRED_LEAD_TIME_MS,
        HAS_AIOSENDSPIN,
        AioSendspinTransport,
    )

    if not HAS_AIOSENDSPIN:
        pytest.skip("aiosendspin not installed")
    from aiosendspin.client import SendspinClient
    from aiosendspin.models.types import PlayerCommand

    captured: list[tuple[SendspinClient, str, str | None]] = []

    async def fake_connect(self, url: str, *, expected_server_id: str | None = None):
        captured.append((self, url, expected_server_id))

    monkeypatch.setattr(SendspinClient, "connect", fake_connect)
    db = Database(tmp_path / "client.sqlite")
    transport = AioSendspinTransport(db, state_dir=tmp_path)
    cid = db.sendspin_client_id(SID)
    await transport.connect(
        SID, cid, "Living Room", "ws://ma.local:8927/sendspin", "ma-1", {}
    )
    assert len(captured) == 1
    client, url, expected_id = captured[0]
    assert url == "ws://ma.local:8927/sendspin"
    assert expected_id == "ma-1"
    assert client.player_support.buffer_capacity == 529200
    cmds = client.state_supported_commands
    assert PlayerCommand.VOLUME in cmds and PlayerCommand.MUTE in cmds
    assert client.required_lead_time_ms == CLIENT_REQUIRED_LEAD_TIME_MS
    assert client.required_lead_time_ms == 2600.0
    assert client.min_buffer_ms == CLIENT_MIN_BUFFER_MS
    assert client.min_buffer_ms >= 500.0
    await transport.disconnect(SID)
    db.db.close()


async def test_availability_failure_retries_and_disconnect_reconnects(tmp_path):
    """S-R6: Failed state report retries; disconnect reconnects without resuming."""
    ctrl, db, _radio, _audio, transport, _outputs, now = _make_control(tmp_path)
    assert ctrl.sendspin is not None and ctrl.proxy is not None
    await ctrl.proxy.refresh()
    ctrl.sendspin._has_subscribers = lambda: True

    fail_state = [True]
    orig_send = transport.send_player_state

    async def maybe_fail_state(sid, *, available, volume, muted):
        if fail_state[0]:
            raise RuntimeError("transient send error")
        await orig_send(sid, available=available, volume=volume, muted=muted)

    transport.send_player_state = maybe_fail_state  # type: ignore[method-assign]
    await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "server": {"url": "ws://ma.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": False,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )
    sess = ctrl.sendspin._sessions[SID]
    # Cache MUST remain None after failed send_player_state.
    assert sess.available_reported is None
    assert sess.failure_reason == "state_report_failed"
    # Recovery succeeds on next tick without losing availability update.
    fail_state[0] = False
    ctrl.sendspin.tick()
    await asyncio.sleep(0.05)
    assert sess.available_reported is True
    assert sess.failure_reason is None

    # Disconnect schedules reconnect after backoff and never resumes playback.
    transport.connected.pop(SID, None)
    transport.callbacks[SID]["disconnect"]()
    assert sess.connected_to_server is False
    now[0] += 5.0
    ctrl.sendspin.tick()
    await asyncio.sleep(0.05)
    assert sess.connected_to_server is True
    assert SID in transport.connected
    assert sess.failure_reason is None
    assert ctrl.proxy.book.live() == []
    await ctrl.sendspin.stop()
    db.db.close()


@pytest.mark.parametrize("retry", [False, True, "timeout"])
async def test_rejection_reports_unavailable_before_recovery(
    tmp_path, retry, monkeypatch
):
    ctrl, db, _radio, _audio, transport, _outputs, now = _make_control(tmp_path)
    assert ctrl.sendspin is not None and ctrl.proxy is not None
    await ctrl.proxy.refresh()
    ctrl.sendspin._has_subscribers = lambda: True

    await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "server": {"url": "ws://ma.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": False,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )
    cbs = transport.callbacks[SID]
    fmt = {"sample_rate": 48000, "channels": 2, "bit_depth": 16}
    cbs["stream_start"](fmt)
    cbs["audio_chunk"](2_000_000, b"A" * 16, fmt)
    sess = ctrl.sendspin._sessions[SID]
    pending = sess.pending_request
    assert pending
    send = transport.send_player_state
    if retry:
        monkeypatch.setattr("bluadio.sendspin.STATE_REPORT_TIMEOUT_S", 0.01)

        async def fail(*args, **kwargs):
            if retry == "timeout":
                await asyncio.Event().wait()
            raise ConnectionError

        transport.send_player_state = fail
    await ctrl.sendspin.reject_request(pending["request_id"], "busy")
    if retry:
        assert sess.available_reported is None
        transport.send_player_state = send
        ctrl.sendspin.tick()
        await asyncio.sleep(0.01)

    assert transport.states[-1][1] is False
    assert sess.pending_request is None and not sess.prebuffer
    ctrl.sendspin.tick()
    await asyncio.sleep(0.01)
    assert transport.states[-1][1] is True
    assert not ctrl.proxy.book.live()
    await ctrl.sendspin.stop()
    db.db.close()


async def test_stream_clear_invalidates_pending_approval_and_reissues(tmp_path):
    """S-R7: stream/clear invalidates pending approval so old request_id cannot acquire."""
    ctrl, db, _radio, _audio, transport, _outputs, _now = _make_control(tmp_path)
    assert ctrl.sendspin is not None and ctrl.proxy is not None
    await ctrl.proxy.refresh()
    ctrl.sendspin._has_subscribers = lambda: True
    await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "server": {"url": "ws://ma.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": False,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )
    cbs = transport.callbacks[SID]
    fmt = {"codec": "pcm", "sample_rate": 48000, "channels": 2, "bit_depth": 16}
    cbs["stream_start"](fmt)
    transport.now_val_us = 1_000_000
    cbs["audio_chunk"](2_000_000, b"\x01\x00" * 16, fmt)
    old_pending = ctrl.sendspin.state()["speakers"][0]["pending_request"]
    assert old_pending is not None
    old_req = old_pending["request_id"]
    old_gen = old_pending["stream_generation"]

    # Full clear invalidates pending_request and advances generation.
    cbs["stream_clear"](None)
    assert ctrl.sendspin.state()["speakers"][0]["pending_request"] is None
    with pytest.raises(Fault) as exc:
        ctrl.proxy.acquire(
            {
                "controller_id": CONTROLLER,
                "bridge_id": db.identity(),
                "speaker_id": SID,
                "device_key": KEY,
                "adapter_id": ADAPTER,
                "lease_id": str(uuid4()),
                "generation": 10,
                "purpose": "playback",
                "route_id": ROUTE,
                "request_id": str(uuid4()),
                "source": "sendspin",
                "source_request_id": old_req,
            },
            CONTROLLER,
        )
    assert exc.value.code == "sendspin_request_expired"

    # New post-clear chunk issues a fresh request_id and new generation.
    cbs["audio_chunk"](2_400_000, b"\x02\x00" * 16, fmt)
    new_pending = ctrl.sendspin.state()["speakers"][0]["pending_request"]
    assert new_pending is not None
    assert new_pending["request_id"] != old_req
    assert new_pending["stream_generation"] > old_gen

    # Partial clear at <= first_frame_ts_us also invalidates pending approval.
    cbs["stream_clear"](2_400_000)
    assert ctrl.sendspin.state()["speakers"][0]["pending_request"] is None
    with pytest.raises(Fault) as exc:
        ctrl.proxy.acquire(
            {
                "controller_id": CONTROLLER,
                "bridge_id": db.identity(),
                "speaker_id": SID,
                "device_key": KEY,
                "adapter_id": ADAPTER,
                "lease_id": str(uuid4()),
                "generation": 11,
                "purpose": "playback",
                "route_id": ROUTE,
                "request_id": str(uuid4()),
                "source": "sendspin",
                "source_request_id": new_pending["request_id"],
            },
            CONTROLLER,
        )
    assert exc.value.code == "sendspin_request_expired"

    # Partial clear strictly after first frame preserves valid approval.
    cbs["audio_chunk"](2_500_000, b"\x03\x00" * 16, fmt)
    cbs["audio_chunk"](2_600_000, b"\x04\x00" * 16, fmt)
    kept_pending = ctrl.sendspin.state()["speakers"][0]["pending_request"]
    assert kept_pending is not None
    cbs["stream_clear"](2_600_000)
    assert (
        ctrl.sendspin.state()["speakers"][0]["pending_request"]["request_id"]
        == (kept_pending["request_id"])
    )
    lease = ctrl.proxy.acquire(
        {
            "controller_id": CONTROLLER,
            "bridge_id": db.identity(),
            "speaker_id": SID,
            "device_key": KEY,
            "adapter_id": ADAPTER,
            "lease_id": str(uuid4()),
            "generation": 12,
            "purpose": "playback",
            "route_id": ROUTE,
            "request_id": str(uuid4()),
            "source": "sendspin",
            "source_request_id": kept_pending["request_id"],
        },
        CONTROLLER,
    )
    assert lease["source"] == "sendspin"
    await ctrl.sendspin.stop()
    db.db.close()


async def test_protocol_client_id_matches_identity_peer_id(tmp_path, monkeypatch):
    """S-R8: Expose real identity.peer_id separately from internal SQLite client_id."""
    from bluadio.sendspin_client import HAS_AIOSENDSPIN, AioSendspinTransport

    if not HAS_AIOSENDSPIN:
        pytest.skip("aiosendspin not installed")
    from aiosendspin.client import SendspinClient

    captured: list[SendspinClient] = []

    async def fake_connect(self, url: str, *, expected_server_id: str | None = None):
        captured.append(self)

    monkeypatch.setattr(SendspinClient, "connect", fake_connect)
    db = Database(tmp_path / "proto.sqlite")
    transport = AioSendspinTransport(db, state_dir=tmp_path)
    internal_id = db.sendspin_client_id(SID)
    await transport.connect(
        SID, internal_id, "Living Room", "ws://ma.local:8927/sendspin", "ma-1", {}
    )
    seed_before = db.sendspin_pairing(SID)["identity_seed"]
    proto_id = transport.protocol_client_id(SID)
    assert proto_id is not None
    assert proto_id != internal_id
    assert proto_id == captured[0]._client_id

    # Reconnect keeps identical Noise seed and protocol_client_id.
    await transport.disconnect(SID)
    assert transport.protocol_client_id(SID) == proto_id
    await transport.connect(
        SID, internal_id, "Living Room", "ws://ma.local:8927/sendspin", "ma-1", {}
    )
    assert db.sendspin_pairing(SID)["identity_seed"] == seed_before
    assert transport.protocol_client_id(SID) == proto_id

    # SendspinManager public state exposes both IDs separately.
    mgr_dir = tmp_path / "mgr"
    mgr_dir.mkdir()
    ctrl, db2, _radio, _audio, fake_t, _outputs, _now = _make_control(mgr_dir)
    await ctrl.proxy.refresh()
    await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "server": {"url": "ws://ma.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": False,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )
    st = ctrl.sendspin.state()["speakers"][0]
    assert st["client_id"] == db2.sendspin_client_id(SID)
    assert st["protocol_client_id"] == fake_t.protocol_client_id(SID)
    await ctrl.sendspin.stop()
    await transport.disconnect(SID)
    db2.db.close()
    db.db.close()


async def test_pipewire_output_clear_respawns_and_blocks_queued_write(monkeypatch):
    """S-R9: clear() terminates old pw-cat, respawns verified pipe, skips stale write."""
    from bluadio.graph import Sink
    from bluadio.sendspin_audio import PipeWireSendspinOutput

    spawned: list = []
    errors: list[str] = []

    class FakeStdin:
        def __init__(self):
            self.written: list[bytes] = []
            self.closed = False

        def is_closing(self):
            return self.closed

        def write(self, data: bytes):
            self.written.append(data)

        async def drain(self):
            await asyncio.sleep(0)

        def close(self):
            self.closed = True

    class FakeProc:
        def __init__(self, *, stuck: bool = False):
            self.stdin = FakeStdin()
            self.returncode = None
            self.killed = False
            self.stuck = stuck
            self._exited = asyncio.Event()

        def kill(self):
            self.killed = True
            if not self.stuck:
                self.returncode = -9
                self._exited.set()

        async def wait(self):
            await self._exited.wait()
            return self.returncode

    class FakeGraph:
        def present(self, _sink):
            return True

        def linked(self, _token, _sink):
            return True

        async def monitor(self, callback):
            callback()
            await asyncio.Event().wait()

    class FakeSnapshot:
        def sink(self, _root, _addr):
            return Sink(id=1, name="bluez_output.demo", serial=42, device=10)

    stuck_next = [False]

    async def fake_exec(*_args, **_kwargs):
        proc = FakeProc(stuck=stuck_next[0])
        spawned.append(proc)
        return proc

    async def fake_snapshot():
        return FakeSnapshot()

    monkeypatch.setattr("bluadio.sendspin_audio.EXIT_TIMEOUT_S", 0.02)
    monkeypatch.setattr("bluadio.sendspin_audio.Graph", FakeGraph)
    monkeypatch.setattr("bluadio.sendspin_audio.snapshot", fake_snapshot)
    monkeypatch.setattr("asyncio.create_subprocess_exec", fake_exec)

    out = PipeWireSendspinOutput()
    await out.start(
        "pw-a",
        ADDRESS,
        {"sample_rate": 48000, "channels": 2, "bit_depth": 16},
        valid=lambda: True,
        on_error=errors.append,
    )
    assert len(spawned) == 1
    first = spawned[0]
    await out.write_pcm(b"\x01\x00" * 4)
    assert len(first.stdin.written) == 1

    # Queue a write while clear() advances _clear_epoch before acquiring _io_lock.
    async with out._io_lock:
        stale_write = asyncio.create_task(out.write_pcm(b"\x02\x00" * 4))
        await asyncio.sleep(0)
        out._clear_epoch += 1
    await stale_write
    assert len(first.stdin.written) == 1

    # Full clear() kills first pw-cat and spawns fresh verified second pw-cat.
    await out.clear()
    assert first.killed is True
    assert first.returncode == -9
    assert len(spawned) == 2
    second = spawned[1]
    await out.write_pcm(b"\x03\x00" * 4)
    assert len(second.stdin.written) == 1

    # If pw-cat refuses to exit on clear(), fail cleanly with zero duplicate spawn.
    second.stuck = True
    await out.clear()
    assert len(spawned) == 2
    assert errors == ["sink_missing"]
    second.returncode = -9
    second._exited.set()
    assert await out.stop() is True

    await out.start(
        "pw-a",
        ADDRESS,
        {"sample_rate": 44100, "channels": 2, "bit_depth": 16},
        valid=lambda: True,
        on_error=errors.append,
    )
    last = spawned[-1]
    finished = asyncio.create_task(out.finish())
    await asyncio.sleep(0)
    assert last.stdin.closed and not last.killed and not finished.done()
    last.returncode = 0
    last._exited.set()
    await finished
    assert await out.stop() and not last.killed


async def test_config_revision_persisted_and_distinguishes_url_only_updates(tmp_path):
    """S-R10: config_revision persists across restart and tracks URL-only updates."""
    from bluadio.sendspin import SendspinManager

    ctrl, db, _radio, _audio, transport, _outputs, _now = _make_control(tmp_path)
    assert ctrl.sendspin is not None and ctrl.proxy is not None
    await ctrl.proxy.refresh()
    res1 = await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "config_revision": "rev-1",
            "server": {"url": "ws://old.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": False,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )
    assert res1["config_revision"] == "rev-1"
    assert "url" not in (res1.get("server") or {})

    # Persisted across restart without leaking server URL.
    reloaded = SendspinManager(
        db,
        lambda: 100.0,
        transport=transport,
        output_factory=None,
        proxy_provider=lambda: ctrl.proxy,
        has_subscribers=lambda: False,
        is_maintenance=lambda: False,
    )
    pub = reloaded.public_config()
    assert pub["config_revision"] == "rev-1"
    assert "url" not in (pub.get("server") or {})

    # URL-only change (same server_id & speakers) updates config_revision.
    res2 = await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "config_revision": "rev-2",
            "server": {"url": "ws://new.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": False,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )
    assert res2["config_revision"] == "rev-2"

    # Invalid config_revision values are rejected with 422.
    for bad in ("", "bad\nrev", 123):
        with pytest.raises(Fault) as exc:
            await ctrl.sendspin.apply_config(
                {"enabled": False, "config_revision": bad, "speakers": {}}
            )
        assert exc.value.status == 422
    await ctrl.sendspin.stop()
    db.db.close()


async def test_apply_config_exposes_draining_until_teardown_confirmed(tmp_path):
    """S-R12: config_revision stays old & config_status is draining until teardown ends."""
    ctrl, db, _radio, _audio, transport, outputs, _now = _make_control(tmp_path)
    assert ctrl.sendspin is not None and ctrl.proxy is not None
    await ctrl.proxy.refresh()
    ctrl.sendspin._has_subscribers = lambda: True
    res1 = await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "config_revision": "rev-1",
            "server": {"url": "ws://ma.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": False,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )
    assert res1["config_status"] == "applied"
    assert res1["config_revision"] == "rev-1"
    assert SID in transport.connected

    # Gate disconnect so teardown stays in progress while GET inspects public_config().
    gate = asyncio.Event()
    entered = asyncio.Event()
    orig_disconnect = transport.disconnect

    async def slow_disconnect(sid: str) -> None:
        entered.set()
        await gate.wait()
        await orig_disconnect(sid)

    transport.disconnect = slow_disconnect  # type: ignore[method-assign]
    apply_task = asyncio.create_task(
        ctrl.sendspin.apply_config(
            {"enabled": False, "config_revision": "rev-2", "speakers": {}}
        )
    )
    await entered.wait()
    mid = ctrl.sendspin.public_config()
    assert mid["config_status"] == "draining"
    assert mid["requested_revision"] == "rev-2"
    assert mid["config_revision"] == "rev-1"
    assert transport.is_connected(SID) is True

    gate.set()
    done = await apply_task
    assert done["config_status"] == "applied"
    assert done["config_revision"] == "rev-2"
    assert done["requested_revision"] == "rev-2"
    assert transport.is_connected(SID) is False

    # Re-enable and start playback, then verify unconfirmed output.stop() stays draining.
    transport.disconnect = orig_disconnect  # type: ignore[method-assign]
    await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "config_revision": "rev-3",
            "server": {"url": "ws://ma.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": False,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )
    cbs = transport.callbacks[SID]
    fmt = {"codec": "pcm", "sample_rate": 48000, "channels": 2, "bit_depth": 16}
    cbs["stream_start"](fmt)
    transport.now_val_us = 1_000_000
    cbs["audio_chunk"](2_000_000, b"\x01\x00" * 16, fmt)
    pending = ctrl.sendspin.state()["speakers"][0]["pending_request"]
    assert pending is not None
    ctrl.proxy.acquire(
        {
            "controller_id": CONTROLLER,
            "bridge_id": db.identity(),
            "speaker_id": SID,
            "device_key": KEY,
            "adapter_id": ADAPTER,
            "lease_id": str(uuid4()),
            "generation": 10,
            "purpose": "playback",
            "route_id": ROUTE,
            "request_id": str(uuid4()),
            "source": "sendspin",
            "source_request_id": pending["request_id"],
        },
        CONTROLLER,
    )
    await asyncio.sleep(0.05)
    outputs[-1].confirm_stop = False
    stuck = await ctrl.sendspin.apply_config(
        {"enabled": False, "config_revision": "rev-4", "speakers": {}}
    )
    assert stuck["config_status"] == "draining"
    assert stuck["requested_revision"] == "rev-4"
    assert stuck["config_revision"] == "rev-3"
    outputs[-1].confirm_stop = True
    await ctrl.sendspin.stop()
    db.db.close()


async def test_disconnect_failure_retry_never_applies_with_wrong_server(tmp_path):
    """S-R13: Failed disconnect on A->B keeps server A & blocks retry until disconnected."""
    ctrl, db, _radio, _audio, transport, _outputs, _now = _make_control(tmp_path)
    assert ctrl.sendspin is not None and ctrl.proxy is not None
    await ctrl.proxy.refresh()
    res1 = await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "config_revision": "rev-1",
            "server": {"url": "ws://a.local:8927/sendspin", "server_id": "srv-a"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": False,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )
    assert res1["config_status"] == "applied"
    assert transport.connected[SID]["server_id"] == "srv-a"

    fail_disconnect = [True]
    disconnect_calls = [0]
    orig_disconnect = transport.disconnect

    async def flaky_disconnect(sid: str) -> None:
        disconnect_calls[0] += 1
        if fail_disconnect[0]:
            raise RuntimeError("socket stuck")
        await orig_disconnect(sid)

    transport.disconnect = flaky_disconnect  # type: ignore[method-assign]
    srv_b_body = {
        "enabled": True,
        "config_revision": "rev-2",
        "server": {"url": "ws://b.local:8927/sendspin", "server_id": "srv-b"},
        "speakers": {
            SID: {
                "enabled": True,
                "route_id": ROUTE,
                "allow_ha_preempt_sendspin": False,
                "allow_sendspin_preempt_ha": False,
            }
        },
    }
    first = await ctrl.sendspin.apply_config(srv_b_body)
    assert first["config_status"] == "failed"
    assert first["config_revision"] == "rev-1"
    assert first["requested_revision"] == "rev-2"
    assert first["server"]["server_id"] == "srv-a"
    assert transport.connected[SID]["server_id"] == "srv-a"
    assert disconnect_calls[0] == 1

    # Retrying identical B while disconnect STILL fails MUST NOT report applied!
    retry = await ctrl.sendspin.apply_config(srv_b_body)
    assert retry["config_status"] == "failed"
    assert retry["config_revision"] == "rev-1"
    assert retry["server"]["server_id"] == "srv-a"
    assert transport.connected[SID]["server_id"] == "srv-a"
    assert disconnect_calls[0] == 2

    # Once disconnect succeeds, retry connects to srv-b and commits applied.
    fail_disconnect[0] = False
    ok = await ctrl.sendspin.apply_config(srv_b_body)
    assert ok["config_status"] == "applied"
    assert ok["config_revision"] == "rev-2"
    assert ok["server"]["server_id"] == "srv-b"
    assert transport.connected[SID]["server_id"] == "srv-b"
    assert disconnect_calls[0] == 3
    await ctrl.sendspin.stop()
    db.db.close()


async def test_failed_config_transaction_survives_sqlite_restart(tmp_path):
    """S-R14: Unfinished/failed config transaction persists across DB reopen."""
    from bluadio.sendspin import SendspinManager

    ctrl, db, _radio, _audio, transport, _outputs, _now = _make_control(tmp_path)
    assert ctrl.sendspin is not None and ctrl.proxy is not None
    await ctrl.proxy.refresh()
    await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "config_revision": "rev-1",
            "server": {"url": "ws://a.local:8927/sendspin", "server_id": "srv-a"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": False,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )

    async def boom_disconnect(_sid: str) -> None:
        raise RuntimeError("disconnect failed")

    transport.disconnect = boom_disconnect  # type: ignore[method-assign]
    failed = await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "config_revision": "rev-2",
            "server": {"url": "ws://b.local:8927/sendspin", "server_id": "srv-b"},
            "speakers": {
                SID: {
                    "enabled": True,
                    "route_id": ROUTE,
                    "allow_ha_preempt_sendspin": False,
                    "allow_sendspin_preempt_ha": False,
                }
            },
        }
    )
    assert failed["config_status"] == "failed"
    db_path = tmp_path / "sendspin.sqlite"
    db.db.close()

    # Reopen SQLite and verify failed transaction state is preserved verbatim.
    db2 = Database(db_path)
    reloaded = SendspinManager(
        db2,
        lambda: 100.0,
        transport=FakeSendspinTransport(),
        output_factory=None,
        proxy_provider=lambda: None,
        has_subscribers=lambda: False,
        is_maintenance=lambda: False,
    )
    pub = reloaded.public_config()
    assert pub["config_status"] == "failed"
    assert pub["config_revision"] == "rev-1"
    assert pub["requested_revision"] == "rev-2"
    assert pub["server"]["server_id"] == "srv-a"
    assert SID in reloaded._pending_teardown
    db2.db.close()


async def test_aiosendspin_transport_disconnect_keeps_client_on_error(tmp_path):
    """S-R15: disconnect() keeps client ref & propagates error until truly disconnected."""
    from bluadio.sendspin_client import AioSendspinTransport

    class StuckClient:
        def __init__(self):
            self.connected = True
            self.fail = True

        async def disconnect(self):
            if self.fail:
                raise RuntimeError("close timeout")
            self.connected = False

    db = Database(tmp_path / "disc.sqlite")
    transport = AioSendspinTransport(db, state_dir=tmp_path)
    client = StuckClient()
    transport._clients[SID] = client
    transport._connected_targets[SID] = ("ws://a.local/sendspin", "srv-a")

    with pytest.raises(RuntimeError, match="close timeout"):
        await transport.disconnect(SID)
    assert transport.is_connected(SID) is True
    assert transport.connected_server(SID) == ("ws://a.local/sendspin", "srv-a")

    client.fail = False
    await transport.disconnect(SID)
    assert transport.is_connected(SID) is False
    assert transport.connected_server(SID) is None
    with pytest.raises(RuntimeError, match="not connected"):
        await transport.send_player_state(SID, available=False, volume=50, muted=False)
    db.db.close()


async def test_failed_disable_after_sqlite_restart_blocks_reconnect_but_keeps_unrelated_speaker(
    tmp_path,
):
    """S-R16: Failed disable/pending_teardown blocks reconnect after restart without blocking unrelated speakers."""

    class FailingDisconnectTransport(FakeSendspinTransport):
        def __init__(self) -> None:
            super().__init__()
            self.fail_disconnect: set[str] = set()

        async def disconnect(self, speaker_id: str) -> None:
            if speaker_id in self.fail_disconnect:
                raise RuntimeError("disconnect failed")
            await super().disconnect(speaker_id)

    # Part 1: Global disable fails -> SQLite reopen -> tick & on_session_change MUST NOT reconnect.
    p1 = tmp_path / "p1"
    p1.mkdir()
    ctrl, db, radio, audio, _, _, now = _make_control(p1)
    transport = FailingDisconnectTransport()
    assert ctrl.sendspin is not None
    ctrl.sendspin._transport = transport
    await ctrl.proxy.refresh()
    res = await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "config_revision": "rev-1",
            "server": {"url": "ws://srv-a.local/sendspin", "server_id": "srv-a"},
            "speakers": {SID: {"enabled": True, "route_id": ROUTE}},
        }
    )
    assert res["config_status"] == "applied"
    assert SID in transport.connected

    transport.fail_disconnect.add(SID)
    failed = await ctrl.sendspin.apply_config(
        {
            "enabled": False,
            "config_revision": "rev-2",
            "server": None,
            "speakers": {},
        }
    )
    assert failed["config_status"] == "failed"
    assert SID in ctrl.sendspin._pending_teardown
    db.db.close()

    # Reopen SQLite in a brand new Control with enrolled session and fresh transport.
    db2 = Database(p1 / "sendspin.sqlite")
    t2 = FakeSendspinTransport()
    ctrl2 = Control(
        Runtime(
            db2,
            lambda: now[0],
            radio,
            audio,
            sendspin_transport=t2,
            sendspin_audio=FakeSendspinOutput,
        )
    )
    ctrl2.persist(
        Session(
            "00000000-0000-4000-8000-000000000009", b"secret", "token-hash", [], True
        )
    )
    await ctrl2.proxy.refresh()
    assert ctrl2.sendspin is not None
    assert ctrl2.sendspin.public_config()["config_status"] == "failed"
    assert SID in ctrl2.sendspin._pending_teardown
    ctrl2.sendspin._session(SID)
    ctrl2.sendspin.tick()
    await asyncio.sleep(0.05)
    assert SID not in t2.connected
    await ctrl2.sendspin.on_session_change(authorized=True)
    assert SID not in t2.connected
    db2.db.close()

    # Part 2: Disabling ONLY SID fails while SID2 remains enabled -> after restart, SID stays blocked and SID2 connects.
    p2 = tmp_path / "p2"
    p2.mkdir()
    sid2 = "00000000-0000-4000-8000-000000000013"
    route2 = "00000000-0000-4000-8000-000000000014"
    addr2 = "12:34:56:78:90:CD"
    key2 = device_key(b"\x02" * 32, addr2)
    ctrl_b, db_b, radio_b, audio_b, _, _, now_b = _make_control(p2)
    with db_b.db:
        db_b.db.execute(
            "INSERT INTO routes VALUES(?,?,?,?,1)",
            (
                sid2,
                key2,
                json.dumps(
                    {
                        "adapter_id": ADAPTER,
                        "device_key": key2,
                        "speaker_id": sid2,
                        "route_id": route2,
                        "bond_state": "paired",
                        "name_revision": 1,
                        "device_name": "Kitchen",
                        "display_name": "Kitchen",
                        "name": "Kitchen",
                        "connection": "connected",
                        "keep_connected": True,
                        "playback": "idle",
                        "volume": 0.5,
                        "muted": False,
                        "error_code": None,
                        "lease_id": None,
                        "generation": None,
                        "command_seq": None,
                    }
                ),
                addr2,
            ),
        )
    tb = FailingDisconnectTransport()
    assert ctrl_b.sendspin is not None
    ctrl_b.sendspin._transport = tb
    await ctrl_b.proxy.refresh()
    res_b = await ctrl_b.sendspin.apply_config(
        {
            "enabled": True,
            "config_revision": "rev-1",
            "server": {"url": "ws://srv-a.local/sendspin", "server_id": "srv-a"},
            "speakers": {
                SID: {"enabled": True, "route_id": ROUTE},
                sid2: {"enabled": True, "route_id": route2},
            },
        }
    )
    assert res_b["config_status"] == "applied"
    assert SID in tb.connected and sid2 in tb.connected

    tb.fail_disconnect.add(SID)
    failed_b = await ctrl_b.sendspin.apply_config(
        {
            "enabled": True,
            "config_revision": "rev-2",
            "server": {"url": "ws://srv-a.local/sendspin", "server_id": "srv-a"},
            "speakers": {
                SID: {"enabled": False, "route_id": ROUTE},
                sid2: {"enabled": True, "route_id": route2},
            },
        }
    )
    assert failed_b["config_status"] == "failed"
    assert SID in ctrl_b.sendspin._pending_teardown
    assert sid2 not in ctrl_b.sendspin._pending_teardown
    db_b.db.close()

    db_b2 = Database(p2 / "sendspin.sqlite")
    tb2 = FakeSendspinTransport()
    ctrl_b2 = Control(
        Runtime(
            db_b2,
            lambda: now_b[0],
            radio_b,
            audio_b,
            sendspin_transport=tb2,
            sendspin_audio=FakeSendspinOutput,
        )
    )
    ctrl_b2.persist(
        Session(
            "00000000-0000-4000-8000-000000000009", b"secret", "token-hash", [], True
        )
    )
    await ctrl_b2.proxy.refresh()
    assert ctrl_b2.sendspin is not None
    ctrl_b2.sendspin._session(SID)
    ctrl_b2.sendspin._session(sid2)
    await ctrl_b2.sendspin.on_session_change(authorized=True)
    assert SID not in tb2.connected
    assert sid2 in tb2.connected
    ctrl_b2.sendspin.tick()
    await asyncio.sleep(0.05)
    assert SID not in tb2.connected
    assert sid2 in tb2.connected
    db_b2.db.close()


async def test_revoke_blocks_reconnect_and_cancels_inflight_connect_until_reenroll(
    tmp_path,
):
    """S-R17: Revoke/missing session blocks reconnect and cancels in-flight connects until re-enrolled."""
    # Unenrolled Control never connects on tick even with saved enabled config.
    p_un = tmp_path / "unenrolled"
    p_un.mkdir()
    ctrl_un, db_un, _, _, t_un, _, _ = _make_control(p_un, enrolled=False)
    await ctrl_un.proxy.refresh()
    assert ctrl_un.sendspin is not None
    ctrl_un.sendspin._enabled = True
    ctrl_un.sendspin._server = {
        "url": "ws://srv-a.local/sendspin",
        "server_id": "srv-a",
    }
    ctrl_un.sendspin._speakers_cfg = {SID: {"enabled": True, "route_id": ROUTE}}
    ctrl_un.sendspin._save_config()
    ctrl_un.sendspin._session(SID)
    ctrl_un.sendspin.tick()
    await asyncio.sleep(0.05)
    assert SID not in t_un.connected
    await ctrl_un.sendspin.on_session_change(authorized=True)
    assert SID not in t_un.connected
    db_un.db.close()

    # Enrolled Control -> active connection -> revoke() -> tick() never reconnects.
    p_en = tmp_path / "enrolled"
    p_en.mkdir()
    ctrl, db, _, _, _, _, now = _make_control(p_en, enrolled=True)

    class GatedTransport(FakeSendspinTransport):
        def __init__(self) -> None:
            super().__init__()
            self.gate: asyncio.Event | None = None
            self.entered = asyncio.Event()

        async def connect(
            self, speaker_id, client_id, client_name, server_url, server_id, callbacks
        ) -> None:
            if self.gate is not None:
                self.entered.set()
                await self.gate.wait()
            await super().connect(
                speaker_id, client_id, client_name, server_url, server_id, callbacks
            )

    transport = GatedTransport()
    assert ctrl.sendspin is not None
    ctrl.sendspin._transport = transport
    await ctrl.proxy.refresh()
    res = await ctrl.sendspin.apply_config(
        {
            "enabled": True,
            "config_revision": "rev-1",
            "server": {"url": "ws://srv-a.local/sendspin", "server_id": "srv-a"},
            "speakers": {SID: {"enabled": True, "route_id": ROUTE}},
        }
    )
    assert res["config_status"] == "applied"
    assert SID in transport.connected
    orig_client_id = ctrl.sendspin._sessions[SID].client_id

    await ctrl.revoke()
    assert SID not in transport.connected
    assert ctrl.session is not None and ctrl.session.token_hash == ""
    for _ in range(3):
        now[0] += 10.0
        ctrl.sendspin.tick()
        await asyncio.sleep(0.02)
    assert SID not in transport.connected
    # Calling on_session_change(True) while token_hash is still empty stays blocked.
    await ctrl.sendspin.on_session_change(authorized=True)
    assert SID not in transport.connected

    # Re-enroll -> reconnects cleanly with preserved config & client identity.
    ctrl.persist(
        Session(
            "00000000-0000-4000-8000-000000000009",
            b"secret",
            "new-token-hash",
            [],
            True,
        )
    )
    await ctrl.sendspin.on_session_change(authorized=True)
    assert SID in transport.connected
    assert ctrl.sendspin._sessions[SID].client_id == orig_client_id

    # In-flight connect suspended on gate is cancelled and left disconnected on revoke().
    await transport.disconnect(SID)
    ctrl.sendspin._sessions[SID].connected_to_server = False
    transport.gate = asyncio.Event()
    connect_task = asyncio.create_task(ctrl.sendspin._connect_speaker(SID))
    await asyncio.wait_for(transport.entered.wait(), timeout=2.0)
    await ctrl.revoke()
    transport.gate.set()
    await asyncio.gather(connect_task, return_exceptions=True)
    assert SID not in transport.connected
    db.db.close()


def _server_config(name):
    return {
        "enabled": True,
        "config_revision": name,
        "server": {"url": f"ws://{name}.local/sendspin", "server_id": name},
        "speakers": {SID: {"enabled": True, "route_id": ROUTE}},
    }


@pytest.mark.parametrize("background", [True, False])
async def test_revoke_retry_recovers_on_reenroll(tmp_path, background):
    ctrl, db, _, _, transport, _, _ = _make_control(tmp_path)
    await ctrl.proxy.refresh()
    manager = ctrl.sendspin
    enrolled = ctrl.session
    await manager.apply_config(_server_config("old"))
    disconnect = transport.disconnect

    async def fail_once(sid):
        transport.disconnect = disconnect
        raise RuntimeError("temporary disconnect failure")

    transport.disconnect = fail_once
    await ctrl.revoke()
    assert SID in manager._pending_teardown
    if background:
        manager.tick()
        await asyncio.gather(*manager._teardown_tasks.values())
        assert not transport.is_connected(SID)
        assert SID not in db.sendspin_config()[1]["pending_teardown"]
    ctrl.persist(enrolled)
    await manager.on_session_change(authorized=True)
    assert SID not in db.sendspin_config()[1]["pending_teardown"]
    assert transport.is_connected(SID)
    await manager.stop()
    db.db.close()


async def test_tick_during_server_switch_cannot_cancel_replacement(tmp_path):
    ctrl, db, _, _, transport, _, _ = _make_control(tmp_path)
    await ctrl.proxy.refresh()
    manager = ctrl.sendspin
    await manager.apply_config(_server_config("old"))
    entered, resume = asyncio.Event(), asyncio.Event()
    disconnect = transport.disconnect
    calls = []

    async def gated(sid):
        calls.append(sid)
        entered.set()
        await resume.wait()
        await disconnect(sid)

    transport.disconnect = gated
    switch = asyncio.create_task(manager.apply_config(_server_config("new")))
    await asyncio.wait_for(entered.wait(), 2)
    resume.set()
    manager.tick()
    result = await asyncio.wait_for(switch, 2)
    await asyncio.gather(*manager._teardown_tasks.values())
    assert calls == [SID]
    assert result["config_status"] == "applied"
    assert transport.connected[SID]["server_id"] == "new"
    await manager.stop()
    db.db.close()


async def test_volume_and_mute_echo_suppression_window(tmp_path):
    """Stale echo markers must never swallow subsequent server volume/mute commands."""
    ctrl, db, _, _, transport, _, now = _make_control(tmp_path)
    await ctrl.proxy.refresh()
    manager = ctrl.sendspin
    await manager.apply_config(_server_config("ma"))
    cbs = transport.callbacks[SID]
    sess = manager._session(SID)
    lease = {"speaker_id": SID, "lease_id": str(uuid4()), "source": "sendspin"}

    # 1. HA sets 20% -> server sets 80% -> server sets 20% -> must end at 20%.
    await manager.set_volume(lease, {"volume": 0.2})
    assert sess.volume == 0.2
    cbs["server_command"]({"command": "volume", "volume": 80})
    assert sess.volume == 0.8
    cbs["server_command"]({"command": "volume", "volume": 20})
    assert sess.volume == 0.2

    # 2. Immediate server echo of HA's 20% within window is suppressed.
    events = []
    orig_emit = manager._emit
    manager._emit = lambda kind, data, speaker_id=None: (
        events.append((kind, data)),
        orig_emit(kind, data, speaker_id=speaker_id),
    )[1]
    await manager.set_volume(lease, {"volume": 0.35})
    events.clear()
    cbs["server_command"]({"command": "volume", "volume": 35})
    assert not events
    assert sess.volume == 0.35

    # 3. After ECHO_SUPPRESS_WINDOW_S expires, same value from server is processed.
    await manager.set_volume(lease, {"volume": 0.4})
    events.clear()
    now[0] += 3.0
    cbs["server_command"]({"command": "volume", "volume": 40})
    assert events
    assert sess.volume == 0.4

    # 4. HA mutes -> server unmutes -> server mutes again -> must end muted.
    await manager.set_mute(lease, {"muted": True})
    assert sess.muted is True
    cbs["server_command"]({"command": "mute", "mute": False})
    assert sess.muted is False
    cbs["server_command"]({"command": "mute", "mute": True})
    assert sess.muted is True

    await manager.stop()
    db.db.close()


async def test_output_delay_measurement_and_lead_time_sync(tmp_path):
    """BlueZ A2DP delay reporting adjusts scheduling and required_lead_time_ms."""
    ctrl, db, _, _, transport, _, _ = _make_control(tmp_path)
    lead_updates = []
    transport.set_required_lead_time_ms = lambda sid, ms: lead_updates.append((sid, ms))
    delay_info = [{"reporting": "available", "current_ms": 180.0}]
    ctrl.sendspin._output_delay = lambda _adapter, _addr: delay_info[0]
    await ctrl.proxy.refresh()
    manager = ctrl.sendspin
    await manager.apply_config(_server_config("ma"))

    state = manager.state()["speakers"][0]
    assert state["output_delay_ms"] == 205.0
    assert state["output_delay_source"] == "a2dp_reported"
    assert lead_updates[-1] == (SID, 2755.0)
    sess = manager._session(SID)
    sess.startup_route = ROUTE
    sess.startup_ms = 520.0
    manager.tick()
    assert lead_updates[-1] == (SID, 1075.0)
    manager._cancel_pending(sess, reason="sendspin_request_expired")
    assert lead_updates[-1] == (SID, 2755.0)
    sess.startup_ms = 520.0
    sess.startup_route = "other"
    manager.tick()
    assert lead_updates[-1] == (SID, 2755.0)

    # Unavailable / malformed / negative / excessive delay falls back to 50 ms.
    for bad in (
        None,
        {"reporting": "unavailable", "current_ms": 180.0},
        {"reporting": "available", "current_ms": -5.0},
        {"reporting": "available", "current_ms": 5000.0},
        {"reporting": "available", "current_ms": True},
        {"reporting": "available", "current_ms": float("nan")},
    ):
        delay_info[0] = bad
        state = manager.state()["speakers"][0]
        assert state["output_delay_ms"] == 50.0
        assert state["output_delay_source"] == "default_fallback"

    # Wired route uses pipewire_estimated (25 ms default).
    with db.db:
        row = db.db.execute("SELECT body FROM routes WHERE sid=?", (SID,)).fetchone()
        body = json.loads(row[0])
        body["adapter_id"] = "pw-wired-demo"
        db.db.execute("UPDATE routes SET body=? WHERE sid=?", (json.dumps(body), SID))
    state = manager.state()["speakers"][0]
    assert state["output_delay_ms"] == 25.0
    assert state["output_delay_source"] == "pipewire_estimated"
    manager.tick()
    assert lead_updates[-1] == (SID, 800.0)

    await manager.stop()
    db.db.close()


async def test_local_announce_duck_restore_and_guards(tmp_path):
    """Local announce ducks PCM output, plays overlay, restores on success/error."""
    ctrl, db, _, _, transport, outputs, _ = _make_control(tmp_path)
    overlay_calls = []
    overlay_mode = ["ok"]
    overlay_started = asyncio.Event()
    overlay_release = asyncio.Event()

    class OverlayAudio(FakeAudio):
        async def play_overlay(self, sid, adapter, address, args, valid):
            overlay_calls.append((sid, adapter, address, dict(args)))
            overlay_started.set()
            if overlay_mode[0] == "block":
                await overlay_release.wait()
            if overlay_mode[0] == "fail":
                raise Fault("playback_failed", 409)
            return {"ended": True}

        async def stop_overlay(self, sid):
            overlay_release.set()
            return True

    overlay_audio = OverlayAudio()
    ctrl.sendspin._audio_provider = lambda: overlay_audio
    ctrl.sendspin._has_subscribers = lambda: True
    await ctrl.proxy.refresh()
    manager = ctrl.sendspin
    assert manager.can_local_announce()
    assert "sendspin_local_announce" in ctrl.state()["capabilities"]
    await manager.apply_config(_server_config("ma"))

    # Acquire a live Sendspin lease.
    cbs = transport.callbacks[SID]
    cbs["stream_start"](
        {"codec": "pcm", "sample_rate": 48000, "channels": 2, "bit_depth": 16}
    )
    cbs["audio_chunk"](
        2_000_000,
        b"\x01\x00" * 16,
        {"sample_rate": 48000, "channels": 2, "bit_depth": 16},
    )
    req_id = manager.state()["speakers"][0]["pending_request"]["request_id"]
    lease_body = {
        "controller_id": CONTROLLER,
        "bridge_id": db.identity(),
        "speaker_id": SID,
        "device_key": KEY,
        "adapter_id": ADAPTER,
        "lease_id": str(uuid4()),
        "generation": 2,
        "purpose": "playback",
        "route_id": ROUTE,
        "request_id": str(uuid4()),
        "source": "sendspin",
        "source_request_id": req_id,
    }
    ctrl.proxy.acquire(lease_body, CONTROLLER)
    await asyncio.sleep(0.02)
    out = outputs[-1]
    duck_history = []
    out.set_duck = lambda f: (duck_history.append(f), f)[1]

    sess = manager._sessions[SID]
    target = {
        "lease_id": lease_body["lease_id"],
        "generation": 2,
        "stream_generation": sess.stream_generation,
        "announce_epoch": sess.announce_epoch,
    }
    for field in target:
        stale = {
            **target,
            field: 99,
            "command": "announce",
            "url": "https://ha.example/old",
        }
        with pytest.raises(Fault) as denied:
            await manager.command(SID, stale)
        assert denied.value.code == "lease_expired"
    assert not overlay_calls

    # User changes volume during ducking; base volume updates independently.
    res = await manager.command(
        SID,
        {
            **target,
            "command": "announce",
            "url": "https://ha.example/tts.mp3",
            "announcement_volume": 0.9,
            "duck_ratio": 0.25,
            "fade_ms": 0,
        },
    )
    assert res["status"] == "finished"
    assert duck_history[0] == 0.25
    assert duck_history[-1] == 1.0
    assert overlay_calls[-1][3]["volume"] == 0.9
    assert not manager.is_announcing(SID)

    # Error inside overlay still restores duck_factor to 1.0.
    duck_history.clear()
    overlay_mode[0] = "fail"
    with pytest.raises(Fault) as exc:
        await manager.command(
            SID,
            {
                **target,
                "command": "announce",
                "url": "https://ha.example/fail.mp3",
                "duck_ratio": 0.1,
                "fade_ms": 0,
            },
        )
    assert exc.value.code == "playback_failed"
    assert duck_history[-1] == 1.0
    assert not manager.is_announcing(SID)

    # Concurrent announce is rejected with 409 busy.
    overlay_mode[0] = "block"
    overlay_started.clear()
    overlay_release.clear()
    task = asyncio.create_task(
        manager.command(
            SID,
            {
                **target,
                "command": "announce",
                "url": "https://ha.example/slow.mp3",
                "fade_ms": 0,
            },
        )
    )
    await asyncio.wait_for(overlay_started.wait(), 2)
    assert manager.is_announcing(SID)
    with pytest.raises(Fault) as busy_exc:
        await manager.command(
            SID,
            {
                **target,
                "command": "announce",
                "url": "https://ha.example/dup.mp3",
                "fade_ms": 0,
            },
        )
    assert busy_exc.value.code == "busy"
    overlay_release.set()
    await task

    for trigger in ("ha_mute", "server_mute", "clear", "restart"):
        overlay_started.clear()
        overlay_release.clear()
        request = {
            **target,
            "command": "announce",
            "url": "https://ha.example/slow",
            "fade_ms": 0,
        }
        active = asyncio.create_task(manager.command(SID, request))
        await asyncio.wait_for(overlay_started.wait(), 2)
        if trigger == "ha_mute":
            await manager.set_mute(lease_body, {"muted": True})
        elif trigger == "server_mute":
            cbs["server_command"]({"command": "mute", "mute": True})
        elif trigger == "clear":
            cbs["stream_clear"](None)
        else:
            cbs["stream_start"](
                {"codec": "pcm", "sample_rate": 48000, "channels": 2, "bit_depth": 16}
            )
        with pytest.raises(Fault) as cancelled:
            await asyncio.wait_for(active, 1)
        assert cancelled.value.code == "lease_expired"
        assert not manager.is_announcing(SID)
        assert duck_history[-1] == 1.0
        if sess.muted:
            await manager.set_mute(lease_body, {"muted": False})
        with pytest.raises(Fault):
            await manager.command(SID, request)
        target.update(
            announce_epoch=sess.announce_epoch, stream_generation=sess.stream_generation
        )

    # stop_lease cancels active announce cleanly.
    overlay_started.clear()
    overlay_release.clear()
    task2 = asyncio.create_task(
        manager.command(
            SID,
            {
                **target,
                "command": "announce",
                "url": "https://ha.example/stop.mp3",
                "fade_ms": 0,
            },
        )
    )
    await asyncio.wait_for(overlay_started.wait(), 2)
    assert await manager.stop_lease(ctrl.proxy.book.get(lease_body["lease_id"]))
    await asyncio.gather(task2, return_exceptions=True)
    assert not manager.is_announcing(SID)

    await manager.stop()
    db.db.close()


async def test_artwork_validation_and_lifecycle(tmp_path):
    """Accept valid JPEG/PNG/BMP artwork in memory only and clear on reset/disconnect."""
    ctrl, db, _, _, transport, _, _ = _make_control(tmp_path)
    await ctrl.proxy.refresh()
    manager = ctrl.sendspin
    assert "sendspin_artwork" in ctrl.state()["capabilities"]
    await manager.apply_config(_server_config("ma"))
    cbs = transport.callbacks[SID]

    jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 32
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

    # Invalid magic bytes and oversized payloads are ignored.
    cbs["artwork"](0, b"NOT_AN_IMAGE")
    assert manager.get_artwork(SID) is None
    cbs["artwork"](0, b"\xff\xd8\xff" + b"\x00" * (1024 * 1024 + 1))
    assert manager.get_artwork(SID) is None
    # Non-zero channels ignored.
    cbs["artwork"](1, jpeg)
    assert manager.get_artwork(SID) is None

    # Valid JPEG stored in memory and hash exposed.
    cbs["artwork"](0, jpeg)
    assert manager.get_artwork(SID) == (jpeg, "image/jpeg")
    h1 = manager.state()["speakers"][0]["artwork_hash"]
    assert isinstance(h1, str) and len(h1) == 16

    # Valid PNG updates hash and content type.
    cbs["artwork"](0, png)
    assert manager.get_artwork(SID) == (png, "image/png")
    h2 = manager.state()["speakers"][0]["artwork_hash"]
    assert h2 != h1

    # Empty payload clears artwork.
    cbs["artwork"](0, b"")
    assert manager.get_artwork(SID) is None
    assert manager.state()["speakers"][0]["artwork_hash"] is None

    # artwork_clear callback clears artwork.
    cbs["artwork"](0, jpeg)
    assert manager.get_artwork(SID) is not None
    cbs["artwork_clear"]()
    assert manager.get_artwork(SID) is None

    # Disconnect clears artwork.
    cbs["artwork"](0, jpeg)
    cbs["disconnect"]()
    assert manager.get_artwork(SID) is None

    await manager.stop()
    db.db.close()


async def test_stop_overlay_timeout_retains_entry_and_stops_output(tmp_path):
    """stop_overlay must keep unconfirmed overlays and stop_lease must stop PCM output."""
    from types import SimpleNamespace

    from bluadio.player import Player

    player = Player(lambda _a: "/org/bluez/hci0", lambda: [])
    attempts = [0]

    async def flaky_close():
        attempts[0] += 1
        if attempts[0] == 1:
            raise TimeoutError("mpv hung")
        overlay.process.returncode = 0

    overlay = SimpleNamespace(
        process=SimpleNamespace(returncode=None), close=flaky_close
    )
    direct = object()
    player.overlays[SID] = direct
    player.sendspin_overlays[SID] = overlay

    # First stop_overlay fails -> entry stays in self.sendspin_overlays!
    assert await player.stop_overlay(SID) is False
    assert player.sendspin_overlays.get(SID) is overlay

    # stop_lease must still stop Sendspin PCM output even when overlay cleanup fails.
    ctrl, db, _, _, transport, outputs, _ = _make_control(tmp_path)
    ctrl.sendspin._audio_provider = lambda: player
    ctrl.sendspin._has_subscribers = lambda: True
    await ctrl.proxy.refresh()
    manager = ctrl.sendspin
    await manager.apply_config(_server_config("ma"))
    cbs = transport.callbacks[SID]
    cbs["stream_start"](
        {"codec": "pcm", "sample_rate": 48000, "channels": 2, "bit_depth": 16}
    )
    cbs["audio_chunk"](
        2_000_000,
        b"\x01\x00" * 16,
        {"sample_rate": 48000, "channels": 2, "bit_depth": 16},
    )
    req_id = manager.state()["speakers"][0]["pending_request"]["request_id"]
    lease_body = {
        "controller_id": CONTROLLER,
        "bridge_id": db.identity(),
        "speaker_id": SID,
        "device_key": KEY,
        "adapter_id": ADAPTER,
        "lease_id": str(uuid4()),
        "generation": 2,
        "purpose": "playback",
        "route_id": ROUTE,
        "request_id": str(uuid4()),
        "source": "sendspin",
        "source_request_id": req_id,
    }
    ctrl.proxy.acquire(lease_body, CONTROLLER)
    await asyncio.sleep(0.02)
    out = outputs[-1]
    attempts[0] = 0
    assert (
        await manager.stop_lease(ctrl.proxy.book.get(lease_body["lease_id"])) is False
    )
    assert out.stopped is True
    assert player.sendspin_overlays.get(SID) is overlay

    # Retry succeeds and clears overlay + lease.
    assert await manager.stop_lease(ctrl.proxy.book.get(lease_body["lease_id"])) is True
    assert SID not in player.sendspin_overlays
    assert player.overlays[SID] is direct

    await manager.stop()
    assert player.overlays[SID] is direct
    db.db.close()


async def test_artwork_http_endpoint_auth_and_cache_headers(tmp_path):
    """GET /v1/sendspin/speakers/{id}/artwork enforces auth, UUID, no-store, no HEAD."""
    from aiohttp.test_utils import TestClient, TestServer

    ctrl, db, _, _, transport, _, _ = _make_control(tmp_path)
    await ctrl.proxy.refresh()
    manager = ctrl.sendspin
    await manager.apply_config(_server_config("ma"))
    cbs = transport.callbacks[SID]
    token_headers = {"Authorization": "Bearer test-token"}
    ctrl.authorized = lambda r: r.headers.get("Authorization") == "Bearer test-token"

    async with TestClient(TestServer(ctrl.app())) as client:
        # Unauthenticated -> 401
        r = await client.get(f"/v1/sendspin/speakers/{SID}/artwork")
        assert r.status == 401

        # Invalid UUID -> 422
        r = await client.get(
            "/v1/sendspin/speakers/not-a-uuid/artwork", headers=token_headers
        )
        assert r.status == 422

        # Empty -> 404
        r = await client.get(
            f"/v1/sendspin/speakers/{SID}/artwork", headers=token_headers
        )
        assert r.status == 404

        # Valid JPEG -> 200 with image/jpeg and Cache-Control: no-store
        jpeg = b"\xff\xd8\xff\xe0" + b"\x42" * 24
        cbs["artwork"](0, jpeg)
        r = await client.get(
            f"/v1/sendspin/speakers/{SID}/artwork", headers=token_headers
        )
        assert r.status == 200
        assert r.content_type == "image/jpeg"
        assert r.headers.get("Cache-Control") == "no-store"
        assert await r.read() == jpeg

        # HEAD disallowed -> 405
        r = await client.head(
            f"/v1/sendspin/speakers/{SID}/artwork", headers=token_headers
        )
        assert r.status == 405

    await manager.stop()
    db.db.close()


@pytest.mark.parametrize("rate", [44100, 48000])
async def test_negotiated_burst_and_levels(tmp_path, rate):
    from bluadio.sendspin_client import CLIENT_BUFFER_BYTES

    ctrl, db, _, _, transport, outputs, _ = _make_control(tmp_path)
    await ctrl.proxy.refresh()
    manager = ctrl.sendspin
    manager._has_subscribers = lambda: True
    await manager.apply_config(_server_config("ma"))
    sess = manager._session(SID)
    idle = {
        "idle": True,
        "connection_epoch": sess.connection_epoch,
        "route_id": ROUTE,
        "command": "volume_set",
        "volume": 0.21,
    }
    with pytest.raises(Fault):
        await manager.command(SID, {**idle, "connection_epoch": "old"})
    await manager.command(SID, idle)
    assert transport.states[-1][2:] == (21, False)
    assert not ctrl.proxy.book.live()
    cbs = transport.callbacks[SID]
    cbs["server_command"]({"command": "volume", "volume": 32})
    cbs["server_command"]({"command": "mute", "mute": True})
    await sess.report_task
    assert transport.states[-1][2:] == (32, True)
    fmt = {"codec": "pcm", "channels": 2, "sample_rate": rate, "bit_depth": 16}
    cbs["stream_start"](fmt)
    chunk = bytes(rate * 4 // 50)
    for i in range(CLIENT_BUFFER_BYTES // len(chunk)):
        cbs["audio_chunk"](2000000 + i * 20000, chunk, fmt)
    pending = sess.pending_request
    assert pending and not sess.failure_reason
    lease = ctrl.proxy.acquire(
        {
            "controller_id": CONTROLLER,
            "bridge_id": db.identity(),
            "speaker_id": SID,
            "device_key": KEY,
            "adapter_id": ADAPTER,
            "lease_id": str(uuid4()),
            "generation": 10,
            "purpose": "playback",
            "route_id": ROUTE,
            "request_id": str(uuid4()),
            "source": "sendspin",
            "source_request_id": pending["request_id"],
        },
        CONTROLLER,
    )
    assert lease["source"] == "sendspin"
    await asyncio.sleep(0.05)

    assert not outputs[0].chunks
    transport.now_val_us = 1_950_000
    sess.active_buffer_event.set()
    await asyncio.sleep(0.02)
    # First frame is due. Keep seven more 20 ms blocks ready, not the whole burst.
    assert len(outputs[0].chunks) == 8
    assert outputs[0].volume == 0.32 and outputs[0].muted
    assert not sess.failure_reason
    with pytest.raises(Fault):
        await manager.command(SID, idle)
    from test_devices import FakeDeviceRadio

    from bluadio.avrcp import normalize_volume
    from bluadio.devices import DeviceManager, _DeviceRecord

    radio = FakeDeviceRadio()
    devices = DeviceManager(db.identity(), db, radio, lambda: 100.0)
    did = str(uuid4())
    devices._records[did] = _DeviceRecord(
        did,
        KEY,
        ADAPTER,
        ADDRESS,
        SID,
        False,
        1,
        "Speaker",
        None,
        ["avrcp"],
        "off",
        [],
        connected=True,
        connection_epoch="bt",
    )
    devices.avrcp.on_connected(did, "bt")
    devices.observe_avrcp_volume(
        did, connection_epoch="bt", raw_volume=72, available=True, signal_seq=1
    )
    radio.can_write_device_volume = lambda adapter, address: (
        (adapter, address) == (ADAPTER, ADDRESS)
    )
    writes = []

    async def write(adapter, address, raw, *, valid, before_write):
        assert valid()
        before_write()
        writes.append(raw)
        return raw

    radio.write_device_volume = write
    ctrl.proxy.device_volume_report = devices.device_volume_report
    ctrl.proxy.set_device_volume = devices.set_device_volume
    ctrl.proxy.mark_mpv_volume = devices.mark_mpv_volume
    ctrl.proxy.command(
        SID,
        {
            "lease_id": lease["lease_id"],
            "generation": 10,
            "request_id": str(uuid4()),
            "command_seq": 1,
            "command": "volume_set",
            "args": {"volume": 0.57, "volume_axis": "device", "connection_epoch": "bt"},
        },
    )
    await ctrl.proxy.work[lease["lease_id"]]
    assert not writes
    assert sess.reported_volume == normalize_volume(72) and outputs[0].volume == 0.32
    cbs["server_command"]({"command": "volume", "volume": 42})
    await sess.remote_volume_task
    assert sess.reported_volume == normalize_volume(53) and outputs[0].volume == 0.32
    devices.observe_avrcp_volume(
        did, connection_epoch="bt", raw_volume=42, available=True, signal_seq=2
    )
    manager.tick()
    await sess.report_task
    assert transport.states[-1][2] == 33
    reports = len(transport.states)
    cbs["server_command"]({"command": "volume", "volume": 33})
    cbs["server_command"]({"command": "mute", "mute": True})
    await asyncio.sleep(0)
    assert len(transport.states) == reports
    with pytest.raises(Fault):
        await manager.set_volume(
            lease, {"volume_axis": "device", "volume": 0.95, "connection_epoch": "old"}
        )
    assert writes == [53]
    await manager.set_volume(lease, {"volume": 0.32})
    assert sess.device_epoch is None and sess.reported_volume == 0.32
    await manager.stop()
    db.db.close()


async def test_sendspin_paired_state_push_and_reset(tmp_path):
    ctrl, db, _radio, _audio, transport, _outputs, _now = _make_control(tmp_path)
    manager = ctrl.sendspin
    assert manager is not None
    transport.paired[SID] = False
    await manager.apply_config(
        {
            "enabled": True,
            "config_revision": "rev-paired-1",
            "server": {"url": "ws://ma.local:8927/sendspin", "server_id": "ma-1"},
            "speakers": {SID: {"enabled": True, "route_id": ROUTE}},
        }
    )
    state = manager.state()["speakers"][0]
    assert state["connected_to_server"] is True
    assert state["paired"] is False

    queue: asyncio.Queue = asyncio.Queue()
    fake_ws = object()
    manager._queues[fake_ws] = queue  # type: ignore[index]
    try:
        # Callback pushes sendspin.state_changed with paired=True.
        transport.callbacks[SID]["pairing_changed"](True)
        event = queue.get_nowait()
        assert event["type"] == "sendspin.state_changed"
        assert event["data"]["paired"] is True
        assert "SP:" not in json.dumps(event)
        assert "token" not in json.dumps(event).lower()
        assert manager.state()["speakers"][0]["paired"] is True

        # Duplicate callback does not emit again.
        transport.callbacks[SID]["pairing_changed"](True)
        assert queue.empty()

        # Disconnect clears paired back to None and emits update.
        transport.callbacks[SID]["disconnect"]()
        await transport.disconnect(SID)
        disc = queue.get_nowait()
        assert disc["type"] == "sendspin.state_changed"
        assert disc["data"]["paired"] is None

        # Reconnect and confirm pairing() returning status="paired" also pushes paired=True.
        transport.paired[SID] = False
        await manager._connect_speaker(SID)
        while not queue.empty():
            queue.get_nowait()
        assert manager.state()["speakers"][0]["paired"] is False
        transport.pairing_result = {"status": "paired"}
        result = await manager.pairing(
            SID,
            {
                "action": "status",
                "request_id": str(uuid4()),
                "config_revision": "rev-paired-1",
                "route_id": ROUTE,
                "server_id": "ma-1",
            },
        )
        assert result == {"status": "paired"}
        pushed = queue.get_nowait()
        assert pushed["type"] == "sendspin.state_changed"
        assert pushed["data"]["paired"] is True

        # Non-bool and disconnected callbacks are ignored; removed speaker does not recreate session.
        manager._on_pairing_changed(SID, 1)  # type: ignore[arg-type]
        assert queue.empty()
        unknown_sid = str(uuid4())
        manager._on_pairing_changed(unknown_sid, True)
        assert unknown_sid not in manager._sessions
        assert (
            db.db.execute(
                "SELECT 1 FROM sendspin_clients WHERE speaker_id=?", (unknown_sid,)
            ).fetchone()
            is None
        )

        # Client replacement (connection_epoch change) during pairing() ignores stale paired status.
        sess = manager._sessions[SID]
        sess.paired = False
        orig_pairing = transport.pairing

        async def replacing_pairing(speaker_id: str, action: str, req_id: str) -> dict:
            sess.connection_epoch = str(uuid4())
            return {"status": "paired"}

        transport.pairing = replacing_pairing  # type: ignore[method-assign]
        try:
            stale_res = await manager.pairing(
                SID,
                {
                    "action": "status",
                    "request_id": str(uuid4()),
                    "config_revision": "rev-paired-1",
                    "route_id": ROUTE,
                    "server_id": "ma-1",
                },
            )
            assert stale_res == {"status": "paired"}
            assert sess.paired is False
            assert queue.empty()
        finally:
            transport.pairing = orig_pairing  # type: ignore[method-assign]

        # connect() failing still_valid clears paired back to None.
        manager._connect_epoch += 1
        sess.paired = True
        sess.connected_to_server = True
        await transport.disconnect(SID)
        orig_connect = transport.connect

        async def revoking_connect(*args, **kwargs):
            await orig_connect(*args, **kwargs)
            manager._revoked = True

        transport.connect = revoking_connect  # type: ignore[method-assign]
        try:
            await manager._connect_speaker(SID)
        finally:
            transport.connect = orig_connect  # type: ignore[method-assign]
        assert sess.paired is None
        assert sess.connected_to_server is False
    finally:
        manager._queues.pop(fake_ws, None)
        await manager.stop()
        db.db.close()


async def test_idle_group_commands_require_controller_and_matching_route(tmp_path):
    """Idle GROUP_COMMANDS succeed for matching route/epoch when controller supports them."""
    ctrl, db, _radio, _audio, transport, _outputs, _now = _make_control(tmp_path)
    await ctrl.proxy.refresh()
    manager = ctrl.sendspin
    assert manager is not None
    manager._has_subscribers = lambda: True
    await manager.apply_config(_server_config("ma"))
    sess = manager._session(SID)
    cbs = transport.callbacks[SID]
    cbs["group_update"](
        {"group_id": "g1", "group_scope": "group", "playback_state": "stopped"}
    )
    cbs["controller_state"]({"active": True, "supported_commands": ["play", "next"]})

    base = {
        "idle": True,
        "group_id": "g1",
        "connection_epoch": sess.connection_epoch,
        "route_id": ROUTE,
    }
    with pytest.raises(Fault) as exc:
        await manager.command(SID, {**base, "group_id": "old", "command": "play"})
    assert exc.value.code == "source_mismatch"
    res = await manager.command(SID, {**base, "command": "play"})
    assert res == {"status": "sent", "command": "play"}
    await manager.command(SID, {**base, "command": "next"})
    assert transport.group_commands == [(SID, "play", {}), (SID, "next", {})]

    # Unsupported command fails with unsupported_feature.
    with pytest.raises(Fault) as exc:
        await manager.command(SID, {**base, "command": "pause"})
    assert exc.value.code == "unsupported_feature"

    # Mismatched epoch fails with source_mismatch.
    with pytest.raises(Fault) as exc:
        await manager.command(
            SID, {**base, "connection_epoch": "stale", "command": "play"}
        )
    assert exc.value.code == "source_mismatch"

    # Inactive controller fails with unsupported_feature.
    cbs["controller_state"]({"active": False, "supported_commands": ["play"]})
    with pytest.raises(Fault) as exc:
        await manager.command(SID, {**base, "command": "play"})
    assert exc.value.code == "unsupported_feature"

    # Active lease rejects idle=True command.
    cbs["controller_state"]({"active": True, "supported_commands": ["play"]})
    fmt = {"codec": "pcm", "sample_rate": 48000, "channels": 2, "bit_depth": 16}
    cbs["stream_start"](fmt)
    transport.now_val_us = 1_000_000
    cbs["audio_chunk"](2_500_000, b"\x01\x00" * 16, fmt)
    pending = manager.state()["speakers"][0]["pending_request"]
    assert pending is not None
    ctrl.proxy.acquire(
        {
            "controller_id": CONTROLLER,
            "bridge_id": db.identity(),
            "speaker_id": SID,
            "device_key": KEY,
            "adapter_id": ADAPTER,
            "lease_id": str(uuid4()),
            "generation": 10,
            "purpose": "playback",
            "route_id": ROUTE,
            "request_id": str(uuid4()),
            "source": "sendspin",
            "source_request_id": pending["request_id"],
        },
        CONTROLLER,
    )
    with pytest.raises(Fault) as exc:
        await manager.command(SID, {**base, "command": "play"})
    assert exc.value.code == "source_mismatch"

    await manager.stop()
    db.db.close()
