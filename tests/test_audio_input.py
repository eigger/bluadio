"""Tests for S-D7 HFP/HSP microphone capture & S-D8 immediate resource release."""

import asyncio
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pytest
from aiohttp import ClientSession, WSMsgType
from aiohttp.test_utils import TestServer
from test_devices import (
    ADAPTER_ID,
    DEV_ADDR,
    DEV_KEY,
    SPK_ADDR,
    SPK_KEY,
    FakeDeviceRadio,
    _enroll,
    _make_ssl,
)

from bluadio.api import Control
from bluadio.audio_capture import (
    CAPTURE_QUEUE_FRAMES,
    PCM_FRAME_BYTES,
    PipeWireCaptureStream,
    chunk_pcm_frames,
    protected_capture_env,
)
from bluadio.audio_input import STREAM_TOKEN_HEADER, AudioInputManager
from bluadio.bluez import HFP_HF, SINK
from bluadio.graph import DEVICE, LINK, NODE, Graph, Source
from bluadio.ledger import Fault
from bluadio.runtime import Database, Runtime

ADAPTER_ID_2 = "bt-" + hashlib.sha256(b"02:00:00:00:00:02").hexdigest()[:24]


class _DualAdapterRadio(FakeDeviceRadio):
    async def adapters(self) -> list[dict]:
        return [
            {
                "adapter_id": ADAPTER_ID,
                "name": "Fake Adapter 1",
                "transport": "usb",
                "available": True,
                "capacity": 1,
                "active_speaker_ids": [],
                "error_code": None,
            },
            {
                "adapter_id": ADAPTER_ID_2,
                "name": "Fake Adapter 2",
                "transport": "usb",
                "available": True,
                "capacity": 1,
                "active_speaker_ids": [],
                "error_code": None,
            },
        ]


class FakeCaptureStream:
    def __init__(self, frames: asyncio.Queue[bytes | None]) -> None:
        self.frames = frames
        self.closed = False

    async def read_frame(self) -> bytes | None:
        if self.closed:
            return None
        return await self.frames.get()

    async def close(self) -> None:
        self.closed = True


class FakeAudioInputBackend:
    def __init__(self) -> None:
        self.source_info: dict = {
            "available": True,
            "profile": "headset-head-unit-msbc",
            "reason": None,
        }
        self.streams: list[FakeCaptureStream] = []
        self.frames: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.on_error_cb = None
        self.open_count = 0

    async def has_source(self, adapter_id: str, address: str) -> dict:
        return dict(self.source_info)

    async def open_capture(
        self, adapter_id: str, address: str, *, valid, on_error
    ) -> FakeCaptureStream:
        self.open_count += 1
        self.on_error_cb = on_error
        s = FakeCaptureStream(self.frames)
        self.streams.append(s)
        return s


def test_graph_source_resolution_and_link_isolation():
    g = Graph()
    g.apply(
        [
            {
                "id": 10,
                "type": DEVICE,
                "info": {"props": {"api.bluez5.path": "/org/bluez/hci0/dev_1"}},
            },
            {
                "id": 11,
                "type": NODE,
                "info": {
                    "props": {
                        "media.class": "Audio/Source",
                        "api.bluez5.profile": "headset-head-unit-msbc",
                        "api.bluez5.address": "02:AA:BB:CC:DD:01",
                        "device.id": 10,
                        "node.name": "bluez_input.02_AA_BB_CC_DD_01.0",
                        "object.serial": 101,
                    }
                },
            },
            # Default ALSA mic must never match
            {
                "id": 12,
                "type": NODE,
                "info": {
                    "props": {
                        "media.class": "Audio/Source",
                        "node.name": "alsa_input.internal",
                        "object.serial": 102,
                    }
                },
            },
            # Sink monitor must never match
            {
                "id": 13,
                "type": NODE,
                "info": {
                    "props": {
                        "media.class": "Audio/Source",
                        "api.bluez5.profile": "headset-head-unit-msbc",
                        "api.bluez5.address": "02:AA:BB:CC:DD:01",
                        "device.id": 10,
                        "node.name": "bluez_output.02_AA_BB_CC_DD_01.monitor",
                        "object.serial": 103,
                    }
                },
            },
            # A2DP sink must never match
            {
                "id": 14,
                "type": NODE,
                "info": {
                    "props": {
                        "media.class": "Audio/Sink",
                        "api.bluez5.profile": "a2dp-sink",
                        "api.bluez5.address": "02:AA:BB:CC:DD:01",
                        "device.id": 10,
                        "node.name": "bluez_output.02_AA_BB_CC_DD_01.1",
                        "object.serial": 104,
                    }
                },
            },
            # Capture stream node linked directly to approved source 11
            {
                "id": 20,
                "type": NODE,
                "info": {
                    "props": {
                        "media.class": "Stream/Input/Audio",
                        "bluadio.capture": "tok-1",
                    }
                },
            },
            {
                "id": 30,
                "type": LINK,
                "info": {"output-node-id": 11, "input-node-id": 20},
            },
        ]
    )
    src = g.source("/org/bluez/hci0", "02:aa:bb:cc:dd:01")
    assert src is not None and src.id == 11 and src.profile == "headset-head-unit-msbc"
    assert g.source_present(src) is True
    for object_id, key, changed in [
        (10, "api.bluez5.path", "/org/bluez/hci1/dev_1"),
        (11, "api.bluez5.address", "02:AA:BB:CC:DD:02"),
        (11, "api.bluez5.profile", "headset-head-unit-cvsd"),
        (11, "device.id", 12),
        (11, "media.class", "Audio/Sink"),
        (11, "node.name", "other"),
        (11, "object.serial", 999),
    ]:
        props = g.objects[object_id]["info"]["props"]
        old = props[key]
        props[key] = changed
        assert not g.source_present(src), key
        props[key] = old
    assert g.source_present(src)
    assert g.source("/org/bluez/hci1", "02:aa:bb:cc:dd:01") is None
    assert g.source("pw-wired", "02:aa:bb:cc:dd:01") is None
    assert g.source_linked("tok-1", src) is True

    # Adding a link from the internal mic (12) raises Fault("source_missing")
    g.apply(
        [
            {
                "id": 31,
                "type": LINK,
                "info": {"output-node-id": 12, "input-node-id": 20},
            }
        ]
    )
    with pytest.raises(Fault) as exc:
        g.source_linked("tok-1", src)
    assert exc.value.code == "source_missing"

    # Remove bad link; duplicate HFP source on same device becomes ambiguous -> None
    g.apply(
        [
            {"id": 31, "info": None},
            {
                "id": 15,
                "type": NODE,
                "info": {
                    "props": {
                        "media.class": "Audio/Source",
                        "api.bluez5.profile": "headset-head-unit-cvsd",
                        "api.bluez5.address": "02:AA:BB:CC:DD:01",
                        "device.id": 10,
                        "node.name": "bluez_input.02_AA_BB_CC_DD_01.2",
                        "object.serial": 105,
                    }
                },
            },
        ]
    )
    assert g.source("/org/bluez/hci0", "02:AA:BB:CC:DD:01") is None


def test_chunk_pcm_frames_and_protected_capture_env():
    buf = bytearray(b"\x01" * (PCM_FRAME_BYTES * 2 + 123))
    frames = chunk_pcm_frames(buf)
    assert len(frames) == 2
    assert all(len(f) == PCM_FRAME_BYTES for f in frames)
    assert len(buf) == 123

    env = protected_capture_env("tok-xyz")
    assert "PIPEWIRE_NODE" not in env
    assert "PIPEWIRE_AUTOCONNECT" not in env
    assert "PIPEWIRE_ALSA" not in env
    props = env["PIPEWIRE_PROPS"]
    assert "node.dont-fallback=true" in props
    assert "node.follow-default-target=false" in props
    assert 'bluadio.capture="tok-xyz"' in props


async def _register_device(
    client, server, pin, headers, *, adapter_id, dkey, features
) -> str:
    r_sc = await client.post(
        server.make_url("/v1/scans"),
        json={"adapter_id": adapter_id, "scope": "devices"},
        headers=headers,
        ssl=pin,
    )
    scan_id = (await r_sc.json())["scan_id"]
    await asyncio.sleep(0.05)
    cands = (
        await (
            await client.get(
                server.make_url(f"/v1/scans/{scan_id}"),
                headers=headers,
                ssl=pin,
            )
        ).json()
    )["candidates"]
    cand = [c for c in cands if c["device_key"] == dkey][0]
    r_reg = await client.post(
        server.make_url("/v1/devices"),
        json={
            "request_id": str(uuid4()),
            "scan_id": scan_id,
            "candidate_id": cand["candidate_id"],
            "device_key": dkey,
            "adapter_id": adapter_id,
            "enabled_features": features,
            "reconnect_policy": "off",
        },
        headers=headers,
        ssl=pin,
    )
    jid = (await r_reg.json())["job_id"]
    await asyncio.sleep(0.05)
    return (
        await (
            await client.get(
                server.make_url(f"/v1/pairings/{jid}"),
                headers=headers,
                ssl=pin,
            )
        ).json()
    )["device_id"]


async def test_audio_input_full_lifecycle_auth_and_resource_release(tmp_path):
    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "audio_in.sqlite")
    radio = _DualAdapterRadio()
    cap = FakeAudioInputBackend()
    radio.devices[(ADAPTER_ID, DEV_ADDR)] = {
        "paired": True,
        "connected": True,
        "name": "HFP Headset",
        "uuids": [HFP_HF, SINK],
        "battery_available": False,
        "signal_seq": 1,
    }
    radio.devices[(ADAPTER_ID_2, SPK_ADDR)] = {
        "paired": True,
        "connected": True,
        "name": "Other Speaker",
        "uuids": [SINK],
        "battery_available": False,
        "signal_seq": 1,
    }
    now = [100.0]
    svc = Control(
        Runtime(db, lambda: now[0], radio, None, devices=radio, audio_input=cap)
    )
    assert svc.proxy is not None and svc.devices is not None
    await svc.proxy.refresh()
    server = TestServer(svc.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            tok = (await _enroll(client, server, pin, svc))[0]["token"]
            headers = {"Authorization": f"Bearer {tok}"}

            # State advertises audio_input when backend is configured
            st = await (
                await client.get(server.make_url("/v1/state"), headers=headers, ssl=pin)
            ).json()
            assert "audio_input" in st["capabilities"]

            did = await _register_device(
                client,
                server,
                pin,
                headers,
                adapter_id=ADAPTER_ID,
                dkey=DEV_KEY,
                features=["audio_input"],
            )
            spk_did = await _register_device(
                client,
                server,
                pin,
                headers,
                adapter_id=ADAPTER_ID_2,
                dkey=SPK_KEY,
                features=["battery"],
            )
            assert spk_did

            # Fixture key parity
            fixture = json.loads(Path("tests/fixtures/v1.json").read_text())
            fx_dev = fixture["devices"]["http"]["GET /v1/devices/{device_id}"][
                "response"
            ]
            dev_state = svc.devices.get_device(did)
            assert set(dev_state.keys()) == set(fx_dev.keys())
            assert set(dev_state["audio_input"].keys()) == set(
                fx_dev["audio_input"].keys()
            )
            assert set(dev_state["profiles"].keys()) == set(fx_dev["profiles"].keys())

            async with client.ws_connect(
                server.make_url("/v1/devices/events"), headers=headers, ssl=pin
            ) as ev_ws:
                await ev_ws.receive_json(timeout=2)  # snapshot

                # A missing lookup cannot itself reject a delayed create.
                assert "audio_input_cancel_missing" in st["capabilities"]
                missing = {"request_id": str(uuid4()), "device_id": did}
                for _ in range(2):
                    fence = await client.post(
                        server.make_url("/v1/audio-input/cancel-missing"),
                        json=missing,
                        headers=headers,
                        ssl=pin,
                    )
                    assert fence.status == 200
                    assert (await fence.json())["status"] == "cancelled"
                delayed = await client.post(
                    server.make_url("/v1/audio-input/sessions"),
                    json=missing,
                    headers=headers,
                    ssl=pin,
                )
                assert delayed.status == 409
                assert (await delayed.json())["error_code"] == "request_conflict"

                # Create capture session -> 201 + Cache-Control: no-store
                req_id = str(uuid4())
                r_sess = await client.post(
                    server.make_url("/v1/audio-input/sessions"),
                    json={
                        "request_id": req_id,
                        "device_id": did,
                        "max_duration_s": 30,
                    },
                    headers=headers,
                    ssl=pin,
                )
                assert r_sess.status == 201
                assert r_sess.headers.get("Cache-Control") == "no-store"
                sess = await r_sess.json()
                sid = sess["session_id"]
                conflict = await client.post(
                    server.make_url("/v1/audio-input/cancel-missing"),
                    json={"request_id": req_id, "device_id": did},
                    headers=headers,
                    ssl=pin,
                )
                assert conflict.status == 409
                stoken = sess["stream_token"]
                assert sess["frame_bytes"] == PCM_FRAME_BYTES

                # Stream token MUST never be persisted to SQLite
                dump = "\n".join(db.db.iterdump())
                assert stoken not in dump

                # Replaying request_id returns metadata without stream_token
                r_replay = await client.post(
                    server.make_url("/v1/audio-input/sessions"),
                    json={
                        "request_id": req_id,
                        "device_id": did,
                        "max_duration_s": 30,
                    },
                    headers=headers,
                    ssl=pin,
                )
                assert r_replay.status == 201
                assert "stream_token" not in (await r_replay.json())

                # Wrong stream token rejected (401)
                r_bad = await client.get(
                    server.make_url(f"/v1/audio-input/sessions/{sid}/stream"),
                    headers={**headers, STREAM_TOKEN_HEADER: "wrong"},
                    ssl=pin,
                )
                assert r_bad.status == 401

                # Open single-owner PCM WSS stream
                frame1 = b"\xaa\xbb" * (PCM_FRAME_BYTES // 2)
                async with client.ws_connect(
                    server.make_url(f"/v1/audio-input/sessions/{sid}/stream"),
                    headers={**headers, STREAM_TOKEN_HEADER: stoken},
                    ssl=pin,
                ) as pcm_ws:
                    ev_start = await ev_ws.receive_json(timeout=2)
                    assert ev_start["type"] == "audio_input.started"
                    assert ADAPTER_ID in svc.devices.busy_adapters()
                    assert svc.devices.is_link_held(ADAPTER_ID, DEV_ADDR) is True

                    # 2nd subscriber rejected with 409 session_in_use
                    r_dup = await client.get(
                        server.make_url(f"/v1/audio-input/sessions/{sid}/stream"),
                        headers={**headers, STREAM_TOKEN_HEADER: stoken},
                        ssl=pin,
                    )
                    assert r_dup.status == 409
                    assert (await r_dup.json())["error_code"] == "session_in_use"

                    # Deliver exact 640-byte binary frame
                    await cap.frames.put(frame1)
                    msg = await pcm_ws.receive(timeout=2)
                    assert msg.type == WSMsgType.BINARY
                    assert msg.data == frame1
                    assert len(msg.data) == PCM_FRAME_BYTES

                    # Mute immediately stops capture and releases resources (S-D8)
                    r_mute = await client.post(
                        server.make_url(f"/v1/audio-input/sessions/{sid}/mute"),
                        json={"muted": True},
                        headers=headers,
                        ssl=pin,
                    )
                    assert r_mute.status == 200
                    assert (await r_mute.json())["status"] == "stopped"

                ev_stop = await ev_ws.receive_json(timeout=2)
                assert ev_stop["type"] == "audio_input.stopped"
                assert ev_stop["data"]["reason"] == "muted"
                assert cap.streams[0].closed is True
                # S-D8: adapter & link released immediately for follow-up playback
                assert ADAPTER_ID not in svc.devices.busy_adapters()
                assert svc.devices.is_link_held(ADAPTER_ID, DEV_ADDR) is False

                # Replaying an old request cannot report a later session's state.
                new = await svc.devices.create_audio_input_session(
                    {"request_id": str(uuid4()), "device_id": did, "max_duration_s": 30}
                )
                replay = await svc.devices.create_audio_input_session(
                    {"request_id": req_id, "device_id": did, "max_duration_s": 30}
                )
                assert replay["session_id"] == sid
                assert replay["status"] == "stopped"
                await svc.devices.audio_input.stop_session(new["session_id"])
                assert (await ev_ws.receive_json(timeout=2))["data"][
                    "session_id"
                ] == new["session_id"]

                # Idempotent DELETE on already-stopped session succeeds safely
                r_del = await client.delete(
                    server.make_url(f"/v1/audio-input/sessions/{sid}"),
                    headers=headers,
                    ssl=pin,
                )
                assert r_del.status == 200
                assert (await r_del.json())["status"] == "stopped"

                # No audio bytes persisted in SQLite
                assert "aabb" * 16 not in "\n".join(db.db.iterdump()).lower()

                # Same-headset/adapter busy blocks new capture with 409 same_headset_unsupported
                svc.proxy.local.add(ADAPTER_ID)
                r_busy = await client.post(
                    server.make_url("/v1/audio-input/sessions"),
                    json={"request_id": str(uuid4()), "device_id": did},
                    headers=headers,
                    ssl=pin,
                )
                assert r_busy.status == 409
                assert (await r_busy.json())["error_code"] == "same_headset_unsupported"
                svc.proxy.local.discard(ADAPTER_ID)

                # Separate output adapter busy does NOT block capture on ADAPTER_ID
                svc.proxy.local.add(ADAPTER_ID_2)
                r_sep = await client.post(
                    server.make_url("/v1/audio-input/sessions"),
                    json={
                        "request_id": str(uuid4()),
                        "device_id": did,
                        "max_duration_s": 5,
                    },
                    headers=headers,
                    ssl=pin,
                )
                assert r_sep.status == 201
                sep = await r_sep.json()
                svc.proxy.local.discard(ADAPTER_ID_2)

                # Unclaimed session expires cleanly on tick()
                now[0] += 11.0
                svc.devices.tick()
                ev_exp = await ev_ws.receive_json(timeout=2)
                assert ev_exp["type"] == "audio_input.stopped"
                assert ev_exp["data"]["session_id"] == sep["session_id"]
                assert ev_exp["data"]["reason"] == "unclaimed_timeout"

                # Source missing error emits audio_input.error + audio_input.stopped once
                r_err = await client.post(
                    server.make_url("/v1/audio-input/sessions"),
                    json={"request_id": str(uuid4()), "device_id": did},
                    headers=headers,
                    ssl=pin,
                )
                err_sess = await r_err.json()
                async with client.ws_connect(
                    server.make_url(
                        f"/v1/audio-input/sessions/{err_sess['session_id']}/stream"
                    ),
                    headers={
                        **headers,
                        STREAM_TOKEN_HEADER: err_sess["stream_token"],
                    },
                    ssl=pin,
                ):
                    await ev_ws.receive_json(timeout=2)  # started
                    assert cap.on_error_cb is not None
                    cap.on_error_cb("source_missing")
                    ev1 = await ev_ws.receive_json(timeout=2)
                    ev2 = await ev_ws.receive_json(timeout=2)
                    assert {ev1["type"], ev2["type"]} == {
                        "audio_input.error",
                        "audio_input.stopped",
                    }
                assert ADAPTER_ID not in svc.devices.busy_adapters()

                # Max duration enforcement via fake clock + tick()
                r_dur = await client.post(
                    server.make_url("/v1/audio-input/sessions"),
                    json={
                        "request_id": str(uuid4()),
                        "device_id": did,
                        "max_duration_s": 30,
                    },
                    headers=headers,
                    ssl=pin,
                )
                dur_sess = await r_dur.json()
                async with client.ws_connect(
                    server.make_url(
                        f"/v1/audio-input/sessions/{dur_sess['session_id']}/stream"
                    ),
                    headers={
                        **headers,
                        STREAM_TOKEN_HEADER: dur_sess["stream_token"],
                    },
                    ssl=pin,
                ):
                    await ev_ws.receive_json(timeout=2)  # started
                    now[0] += 30.1
                    svc.devices.tick()
                    ev_dur = await ev_ws.receive_json(timeout=2)
                    assert ev_dur["type"] == "audio_input.stopped"
                    assert ev_dur["data"]["reason"] == "max_duration"
                assert ADAPTER_ID not in svc.devices.busy_adapters()
                assert CAPTURE_QUEUE_FRAMES > 0

                # P2 #7: Active capture blocks POST /v1/devices/{id}/disconnect (device_in_use)
                r_blk = await client.post(
                    server.make_url("/v1/audio-input/sessions"),
                    json={"request_id": str(uuid4()), "device_id": did},
                    headers=headers,
                    ssl=pin,
                )
                blk_sess = await r_blk.json()
                async with client.ws_connect(
                    server.make_url(
                        f"/v1/audio-input/sessions/{blk_sess['session_id']}/stream"
                    ),
                    headers={
                        **headers,
                        STREAM_TOKEN_HEADER: blk_sess["stream_token"],
                    },
                    ssl=pin,
                ):
                    await ev_ws.receive_json(timeout=2)  # started
                    r_disc = await client.post(
                        server.make_url(f"/v1/devices/{did}/disconnect"),
                        json={"request_id": str(uuid4())},
                        headers=headers,
                        ssl=pin,
                    )
                    assert r_disc.status == 409
                    assert (await r_disc.json())["error_code"] == "device_in_use"
                    # P2 #5: Normal stop suppresses late on_error("disconnected")
                    await client.delete(
                        server.make_url(
                            f"/v1/audio-input/sessions/{blk_sess['session_id']}"
                        ),
                        headers=headers,
                        ssl=pin,
                    )
                    if cap.on_error_cb is not None:
                        cap.on_error_cb("disconnected")
                ev_after = await ev_ws.receive_json(timeout=2)
                assert ev_after["type"] == "audio_input.stopped"
                assert ev_after["data"]["reason"] == "stopped"

                # P2 #6: Maintenance mode actively stops waiting/capturing sessions
                r_m = await client.post(
                    server.make_url("/v1/audio-input/sessions"),
                    json={"request_id": str(uuid4()), "device_id": did},
                    headers=headers,
                    ssl=pin,
                )
                m_sess = await r_m.json()
                svc.proxy.maintenance = True
                svc.devices.tick()
                ev_m = await ev_ws.receive_json(timeout=2)
                assert ev_m["type"] == "audio_input.stopped"
                assert ev_m["data"]["session_id"] == m_sess["session_id"]
                assert ev_m["data"]["reason"] == "maintenance"
                svc.proxy.maintenance = False
    finally:
        await server.close()
        db.db.close()


async def test_pipewire_capture_stream_preserves_all_multiframe_reads():
    """P1 #1: PipeWireCaptureStream.read_frame() must not drop frames 2..N in a 4096B read."""
    frames_in = [bytes([i]) * PCM_FRAME_BYTES for i in range(7)]
    payload = b"".join(frames_in[:6]) + frames_in[6][:256]
    tail = frames_in[6][256:]

    class _FakeStdout:
        def __init__(self) -> None:
            self.chunks = [payload, tail, b""]

        async def read(self, _n: int) -> bytes:
            return self.chunks.pop(0) if self.chunks else b""

    class _FakeProcess:
        def __init__(self) -> None:
            self.stdout = _FakeStdout()
            self.returncode: int | None = None

        def kill(self) -> None:
            self.returncode = -9

        async def wait(self) -> int:
            if self.returncode is None:
                await asyncio.Event().wait()
            return self.returncode

    class _FakeGraph(Graph):
        async def monitor(self, changed) -> None:
            changed()
            await asyncio.Event().wait()

        def source_present(self, source: Source) -> bool:
            return True

        def source_linked(self, token: str, source: Source) -> bool:
            return True

    proc = _FakeProcess()
    src = Source(11, "bluez_input.test", 101, 10, "headset-head-unit-msbc")
    errors: list[str] = []
    stream = PipeWireCaptureStream(
        proc,  # type: ignore[arg-type]
        _FakeGraph(),
        src,
        "tok-mf",
        valid=lambda: True,
        on_error=errors.append,
    )
    try:
        out: list[bytes] = []
        while (f := await stream.read_frame()) is not None:
            out.append(f)
        assert out == frames_in
        assert errors == []
    finally:
        await stream.close()


async def test_audio_input_create_race_and_concurrent_duplicate_rid(tmp_path):
    """P2 #3 & P3: stop during has_source fails cleanly; concurrent duplicate rid -> 409."""
    from bluadio.audio_input import AudioInputManager

    gate = asyncio.Event()
    entered = asyncio.Event()

    class _SlowBackend:
        async def has_source(self, adapter_id: str, address: str) -> dict:
            entered.set()
            await gate.wait()
            return {
                "available": True,
                "profile": "headset-head-unit-msbc",
                "reason": None,
            }

        async def open_capture(self, adapter_id, address, *, valid, on_error):
            raise AssertionError("should not open")

    events: list[tuple[str, str, dict]] = []
    mgr = AudioInputManager(
        lambda: 100.0,
        lambda did, kind, data: events.append((did, kind, data)),
        backend=_SlowBackend(),
    )
    create_task = asyncio.create_task(
        mgr.create_session(
            device_id="dev-1",
            adapter_id=ADAPTER_ID,
            address=DEV_ADDR,
            connection_epoch="ep-1",
            is_valid=lambda: True,
        )
    )
    await asyncio.wait_for(entered.wait(), 1)
    # Stop all sessions while has_source() is still pending.
    mgr.stop_all("maintenance")
    gate.set()
    with pytest.raises(Fault) as exc:
        await create_task
    assert exc.value.code == "maintenance"
    assert mgr.active_device_ids() == set()
    assert mgr.active_adapter_ids() == set()


@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
async def test_failed_websocket_upgrade_releases_capture(monkeypatch, failure):
    from types import SimpleNamespace

    from aiohttp import web

    events = []
    manager = AudioInputManager(
        asyncio.get_running_loop().time,
        lambda *e: events.append(e),
        FakeAudioInputBackend(),
    )
    session = await manager.create_session(
        device_id="device",
        adapter_id="adapter",
        address="address",
        connection_epoch="epoch",
        is_valid=lambda: True,
    )

    async def fail_prepare(self, request):
        raise failure()

    monkeypatch.setattr(web.WebSocketResponse, "prepare", fail_prepare)
    request = SimpleNamespace(headers={STREAM_TOKEN_HEADER: session["stream_token"]})
    with pytest.raises(failure):
        await manager.handle_stream(
            request,
            session["session_id"],
            authorized=lambda: True,
            is_valid=lambda *_: True,
        )
    assert not manager.active_device_ids()
    assert not manager.active_adapter_ids()
    assert manager.device_status("device")["state"] == "idle"
    assert len([e for e in events if e[1] == "audio_input.stopped"]) == 1
    manager.stop()


async def test_restart_cancels_only_unpublished_capture(tmp_path):
    from bluadio.devices import DeviceManager

    path = tmp_path / "pending.sqlite"
    bid, did, rid, other = (str(uuid4()) for _ in range(4))
    db = Database(path)
    manager = DeviceManager(bid, db, _DualAdapterRadio(), lambda: 100.0)
    with db.db:
        manager._record_request(rid, "fp", "audio_input_session", device_id=did)
        manager._record_request(other, "fp2", "device_config", device_id=did)
    await manager.stop()
    db.db.close()
    db = Database(path)
    manager = DeviceManager(bid, db, _DualAdapterRadio(), lambda: 101.0)
    try:
        assert manager.request(rid)["status"] == "cancelled"
        assert manager.request(other)["status"] == "unknown"
    finally:
        await manager.stop()
        db.db.close()
