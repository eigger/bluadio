"""Tests for S-D9 same-headset profile transitions, explicit restore, and restart recovery."""

import asyncio
import json
from pathlib import Path
from uuid import uuid4

from aiohttp import ClientSession
from aiohttp.test_utils import TestServer
from test_audio_input import FakeAudioInputBackend
from test_devices import (
    ADAPTER_ID,
    DEV_ADDR,
    DEV_KEY,
    FakeDeviceRadio,
    _enroll,
    _make_ssl,
)

from bluadio.api import Control
from bluadio.audio_capture import CAPTURE_QUEUE_FRAMES, PCM_FRAME_BYTES
from bluadio.audio_input import STREAM_TOKEN_HEADER
from bluadio.bluez import HFP_HF, SINK
from bluadio.ledger import Fault
from bluadio.profile_switch import A2DP_PROFILE, HFP_PROFILE, _find_profile_index
from bluadio.runtime import Database, Runtime


class FakeProfileBackend:
    def __init__(self) -> None:
        self.profile = A2DP_PROFILE
        self.output_ready = True
        self.input_ready = False
        self.calls: list[tuple[str, str, str]] = []
        self.fail_target: str | None = None
        self.switch_gate: asyncio.Event | None = None
        self.switch_entered: asyncio.Event | None = None

    async def current_profile(self, adapter_id: str, address: str) -> dict:
        return {
            "profile": self.profile,
            "output_ready": self.output_ready,
            "input_ready": self.input_ready,
        }

    async def switch_profile(
        self, adapter_id: str, address: str, target_profile: str, *, valid
    ) -> dict:
        self.calls.append((adapter_id, address.upper(), target_profile))
        if self.switch_entered is not None:
            self.switch_entered.set()
        if self.switch_gate is not None:
            await self.switch_gate.wait()
        if not valid():
            raise Fault("cancelled", 409)
        if self.fail_target == target_profile:
            raise Fault("profile_switch_failed", 409)
        self.profile = target_profile
        if target_profile == HFP_PROFILE:
            self.output_ready = False
            self.input_ready = True
        else:
            self.output_ready = True
            self.input_ready = False
        return {
            "profile": self.profile,
            "output_ready": self.output_ready,
            "input_ready": self.input_ready,
        }


async def _register_headset(
    client, server, pin, headers, *, same_headset_switching: bool = False
) -> str:
    r_sc = await client.post(
        server.make_url("/v1/scans"),
        json={"adapter_id": ADAPTER_ID, "scope": "devices"},
        headers=headers,
        ssl=pin,
    )
    scan_id = (await r_sc.json())["scan_id"]
    await asyncio.sleep(0.05)
    cand = (
        await (
            await client.get(
                server.make_url(f"/v1/scans/{scan_id}"),
                headers=headers,
                ssl=pin,
            )
        ).json()
    )["candidates"][0]
    r_reg = await client.post(
        server.make_url("/v1/devices"),
        json={
            "request_id": str(uuid4()),
            "scan_id": scan_id,
            "candidate_id": cand["candidate_id"],
            "device_key": DEV_KEY,
            "adapter_id": ADAPTER_ID,
            "enabled_features": ["audio_output", "audio_input"],
            "same_headset_switching": same_headset_switching,
            "reconnect_policy": "off",
        },
        headers=headers,
        ssl=pin,
    )
    assert r_reg.status == 202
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


async def test_d9_default_disabled_and_fixture_parity(tmp_path):
    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "d9_default.sqlite")
    radio = FakeDeviceRadio()
    cap = FakeAudioInputBackend()
    prof = FakeProfileBackend()
    radio.devices[(ADAPTER_ID, DEV_ADDR)] = {
        "paired": True,
        "connected": True,
        "name": "Combo Headset",
        "uuids": [HFP_HF, SINK],
        "battery_available": False,
        "signal_seq": 1,
    }
    svc = Control(
        Runtime(
            db,
            lambda: 100.0,
            radio,
            None,
            devices=radio,
            audio_input=cap,
            profile_switch=prof,
        )
    )
    assert svc.proxy is not None and svc.devices is not None
    await svc.proxy.refresh()
    server = TestServer(svc.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            tok = (await _enroll(client, server, pin, svc))[0]["token"]
            headers = {"Authorization": f"Bearer {tok}"}

            st = await (
                await client.get(server.make_url("/v1/state"), headers=headers, ssl=pin)
            ).json()
            assert "output_recovery" in st["capabilities"]

            did = await _register_headset(
                client, server, pin, headers, same_headset_switching=False
            )

            # Fixture parity check for GET /v1/devices/{device_id} and restore-output
            fixture = json.loads(Path("tests/fixtures/v1.json").read_text())
            fx_dev = fixture["devices"]["http"]["GET /v1/devices/{device_id}"][
                "response"
            ]
            fx_restore = fixture["devices"]["http"][
                "POST /v1/devices/{device_id}/restore-output"
            ]["response"]
            assert set(fx_restore.keys()) == set(fx_dev.keys())
            dev_state = svc.devices.get_device(did)
            assert set(dev_state.keys()) == set(fx_dev.keys())
            assert dev_state["profile_transition"] == "idle"
            assert dev_state["same_headset_switching"] is False

            # Switching remains disabled until configured for this device.
            r_cap = await client.post(
                server.make_url("/v1/audio-input/sessions"),
                json={
                    "request_id": str(uuid4()),
                    "device_id": did,
                    "same_headset": True,
                    "pause_confirmed": True,
                },
                headers=headers,
                ssl=pin,
            )
            assert r_cap.status == 409
            assert (await r_cap.json())["error_code"] == "same_headset_unsupported"
            assert prof.calls == []

            r_cfg = await client.put(
                server.make_url(f"/v1/devices/{did}/config"),
                json={
                    "request_id": str(uuid4()),
                    "config_revision": 2,
                    "enabled_features": ["audio_output", "audio_input"],
                    "reconnect_policy": "off",
                    "same_headset_switching": True,
                },
                headers=headers,
                ssl=pin,
            )
            assert r_cfg.status == 200
            assert (await r_cfg.json())["same_headset_switching"] is True
            created = await svc.devices.create_audio_input_session(
                {
                    "request_id": str(uuid4()),
                    "device_id": did,
                    "same_headset": True,
                    "pause_confirmed": True,
                }
            )
            assert created["status"] == "waiting"
            svc.devices.update_config(
                did,
                {
                    "request_id": str(uuid4()),
                    "config_revision": 3,
                    "enabled_features": ["audio_output", "audio_input"],
                    "reconnect_policy": "off",
                    "same_headset_switching": False,
                },
            )
            await asyncio.wait_for(svc.devices._restore_tasks[did], 2)
            assert svc.devices.audio_input.device_status(did)["state"] == "idle"
            assert [call[2] for call in prof.calls] == [HFP_PROFILE, A2DP_PROFILE]
    finally:
        await server.close()
        db.db.close()


async def test_d9_opt_in_transition_restore_failure_explicit_recovery_and_restart(
    tmp_path,
    monkeypatch,
):
    ctx, pin = _make_ssl(tmp_path)
    db_path = tmp_path / "d9_optin.sqlite"
    db = Database(db_path)
    radio = FakeDeviceRadio()
    cap = FakeAudioInputBackend()
    prof = FakeProfileBackend()
    radio.devices[(ADAPTER_ID, DEV_ADDR)] = {
        "paired": True,
        "connected": True,
        "name": "Combo Headset",
        "uuids": [HFP_HF, SINK],
        "battery_available": False,
        "signal_seq": 1,
    }
    now = [100.0]
    svc = Control(
        Runtime(
            db,
            lambda: now[0],
            radio,
            None,
            devices=radio,
            audio_input=cap,
            profile_switch=prof,
        )
    )
    assert svc.proxy is not None and svc.devices is not None
    await svc.proxy.refresh()
    server = TestServer(svc.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            tok = (await _enroll(client, server, pin, svc))[0]["token"]
            headers = {"Authorization": f"Bearer {tok}"}
            did = await _register_headset(
                client, server, pin, headers, same_headset_switching=True
            )

            request = {"device_id": did, "same_headset": True, "pause_confirmed": True}

            async def capture(**changes):
                return await client.post(
                    server.make_url("/v1/audio-input/sessions"),
                    json={**request, "request_id": str(uuid4()), **changes},
                    headers=headers,
                    ssl=pin,
                )

            other = await svc.devices.audio_input.create_session(
                device_id="other",
                adapter_id=ADAPTER_ID,
                address=DEV_ADDR,
                connection_epoch="other",
                is_valid=lambda: True,
            )
            blocked = await capture()
            assert (await blocked.json())["error_code"] == "busy"
            assert prof.calls == []
            svc.devices.audio_input.abort_waiting(other["session_id"])

            # Invalid duration and unknown or unready output must not switch profiles.
            for changes in (
                {"max_duration_s": 0},
                {"max_duration_s": 999999},
                {"max_duration_s": 10**400},
            ):
                response = await capture(**changes)
                assert response.status == 422
            for profile, ready in (
                (None, True),
                (A2DP_PROFILE, False),
                ("other", True),
            ):
                prof.profile, prof.output_ready = profile, ready
                response = await capture()
                assert response.status == 409
                assert (await response.json())["error_code"] == "source_unavailable"
            assert prof.calls == []
            prof.profile, prof.output_ready = A2DP_PROFILE, True

            # A failed durable intent leaves idle state and never calls the backend.
            import sqlite3

            original_save = svc.devices._save_record

            def fail_intent(rec):
                if svc.devices.profiles.get(did).changed_profile:
                    raise sqlite3.OperationalError("disk full")
                return original_save(rec)

            with monkeypatch.context() as patch:
                patch.setattr(svc.devices, "_save_record", fail_intent)
                response = await capture()
                assert (await response.json())["error_code"] == "storage_error"
            assert prof.calls == []
            assert svc.devices.profiles.get(did).state == "idle"

            # Without pause_confirmed -> 409 pause_not_confirmed
            rejected_id = str(uuid4())
            r_nopause = await client.post(
                server.make_url("/v1/audio-input/sessions"),
                json={
                    "request_id": rejected_id,
                    "device_id": did,
                    "same_headset": True,
                    "pause_confirmed": False,
                },
                headers=headers,
                ssl=pin,
            )
            assert r_nopause.status == 409
            assert (await r_nopause.json())["error_code"] == "pause_not_confirmed"

            assert svc.devices.request(rejected_id)["status"] == "failed"

            prof.fail_target = HFP_PROFILE
            failed_id = str(uuid4())
            failed = await capture(request_id=failed_id)
            assert (await failed.json())["error_code"] == "profile_switch_failed"
            assert svc.devices.request(failed_id)["status"] == "failed"
            assert svc.devices.get_device(did)["profile_transition"] == "idle"
            prof.fail_target = None

            # Pause switch in mid-flight: preparing holds link (suppresses idle disconnect)
            # and blocks new audio playback; never reports "capturing" yet!
            entered = asyncio.Event()
            gate = asyncio.Event()
            prof.switch_entered = entered
            prof.switch_gate = gate
            creating_id = str(uuid4())
            create_task = asyncio.create_task(
                client.post(
                    server.make_url("/v1/audio-input/sessions"),
                    json={
                        "request_id": creating_id,
                        "device_id": did,
                        "same_headset": True,
                        "pause_confirmed": True,
                    },
                    headers=headers,
                    ssl=pin,
                )
            )
            await asyncio.wait_for(entered.wait(), 1)
            assert svc.devices.request(creating_id)["status"] == "pending"
            conflict = await client.post(
                server.make_url("/v1/audio-input/cancel-missing"),
                json={"request_id": creating_id, "device_id": did},
                headers=headers,
                ssl=pin,
            )
            assert conflict.status == 409
            assert svc.devices.request(creating_id)["status"] == "pending"
            assert svc.devices.get_device(did)["profile_transition"] == "preparing"
            assert svc.devices.is_link_held(ADAPTER_ID, DEV_ADDR) is True
            assert ADAPTER_ID in svc.devices.busy_adapters()
            # A separate capture cannot enter while the adapter is reserved.
            blocked = await capture(same_headset=False)
            assert blocked.status == 409
            assert (await blocked.json())["error_code"] == "busy"
            # P1 #1: sync() during live preparing must NOT corrupt state to restore_failed
            await svc.devices.sync()
            assert svc.devices.get_device(did)["profile_transition"] == "preparing"
            gate.set()
            r_sess = await create_task
            assert r_sess.status == 201
            sess = await r_sess.json()
            prof.switch_entered = None
            prof.switch_gate = None
            # Still "preparing" until capture stream actually opens!
            assert svc.devices.get_device(did)["profile_transition"] == "preparing"

            async with client.ws_connect(
                server.make_url(
                    f"/v1/audio-input/sessions/{sess['session_id']}/stream"
                ),
                headers={**headers, STREAM_TOKEN_HEADER: sess["stream_token"]},
                ssl=pin,
            ):
                await asyncio.sleep(0.05)
                assert svc.devices.get_device(did)["profile_transition"] == "capturing"
                # P1 #1: sync() during live capturing must NOT corrupt state
                await svc.devices.sync()
                assert svc.devices.get_device(did)["profile_transition"] == "capturing"
                # Restore rejected while capturing
                r_rest_busy = await client.post(
                    server.make_url(f"/v1/devices/{did}/restore-output"),
                    json={"request_id": str(uuid4())},
                    headers=headers,
                    ssl=pin,
                )
                assert r_rest_busy.status == 409
                assert (await r_rest_busy.json())["error_code"] == "busy"
                # Stop capture -> auto-restore A2DP
                r_stop = await client.delete(
                    server.make_url(f"/v1/audio-input/sessions/{sess['session_id']}"),
                    headers=headers,
                    ssl=pin,
                )
                assert r_stop.status == 200
            await asyncio.sleep(0.1)
            d_after = svc.devices.get_device(did)
            assert d_after["profile_transition"] == "idle"
            assert d_after["output_ready"] is True
            assert prof.profile == A2DP_PROFILE

            # Restore failure enters restore_failed and blocks new capture
            prof.fail_target = A2DP_PROFILE
            r_s2 = await client.post(
                server.make_url("/v1/audio-input/sessions"),
                json={
                    "request_id": str(uuid4()),
                    "device_id": did,
                    "same_headset": True,
                    "pause_confirmed": True,
                },
                headers=headers,
                ssl=pin,
            )
            sess2 = await r_s2.json()
            await client.delete(
                server.make_url(f"/v1/audio-input/sessions/{sess2['session_id']}"),
                headers=headers,
                ssl=pin,
            )
            await asyncio.sleep(0.1)
            d_fail = svc.devices.get_device(did)
            assert d_fail["profile_transition"] == "restore_failed"
            assert d_fail["output_ready"] is False
            # New capture blocked while restore_failed
            r_blk = await client.post(
                server.make_url("/v1/audio-input/sessions"),
                json={"request_id": str(uuid4()), "device_id": did},
                headers=headers,
                ssl=pin,
            )
            assert r_blk.status == 409
            assert (await r_blk.json())["error_code"] == "restore_failed"

            # Explicit POST /v1/devices/{id}/restore-output succeeds & is idempotent
            prof.fail_target = None
            restore_rid = str(uuid4())
            r_fix = await client.post(
                server.make_url(f"/v1/devices/{did}/restore-output"),
                json={"request_id": restore_rid},
                headers=headers,
                ssl=pin,
            )
            assert r_fix.status == 200
            d_ok = await r_fix.json()
            assert d_ok["profile_transition"] == "idle"
            assert d_ok["output_ready"] is True
            # Fixture parity check for restore-output payload
            fixture = json.loads(Path("tests/fixtures/v1.json").read_text())
            fx_restore = fixture["devices"]["http"][
                "POST /v1/devices/{device_id}/restore-output"
            ]["response"]
            assert set(d_ok.keys()) == set(fx_restore.keys())
            # Replay same request_id returns 200 without re-switching profile
            calls_before = len(prof.calls)
            r_dup = await client.post(
                server.make_url(f"/v1/devices/{did}/restore-output"),
                json={"request_id": restore_rid},
                headers=headers,
                ssl=pin,
            )
            assert r_dup.status == 200
            assert len(prof.calls) == calls_before

            # Restart reconciliation: persisted "capturing" with HFP active -> restore_failed
            # (never revives capture or playback)
            prof.profile = HFP_PROFILE
            prof.output_ready = False
            prof.input_ready = True
            rec = svc.devices._records[did]
            svc.devices.profiles.mark_capturing(did, "old-sess")
            svc.devices.profiles.get(did).state = "capturing"
            svc.devices.profiles.get(did).changed_profile = True
            svc.devices._persist_transition(rec)
    finally:
        await server.close()

    svc2 = Control(
        Runtime(
            db,
            lambda: now[0],
            radio,
            None,
            devices=radio,
            audio_input=cap,
            profile_switch=prof,
        )
    )
    assert svc2.devices is not None
    await svc2.devices.sync()
    d_rec = svc2.devices.get_device(did)
    assert d_rec["profile_transition"] == "restore_failed"
    assert d_rec["output_ready"] is False
    assert svc2.devices.audio_input.active_device_ids() == set()

    # P2 #9: In-process poll does NOT silently clear restore_failed without explicit restore-output
    prof.profile = A2DP_PROFILE
    prof.output_ready = True
    await svc2.devices.sync()
    assert svc2.devices.get_device(did)["profile_transition"] == "restore_failed"

    # Restart reconciliation (needs_reconcile=True) WITH verified A2DP recovers to idle
    svc3 = Control(
        Runtime(
            db,
            lambda: now[0],
            radio,
            None,
            devices=radio,
            audio_input=cap,
            profile_switch=prof,
        )
    )
    assert svc3.devices is not None
    await svc3.devices.sync()
    d_rec2 = svc3.devices.get_device(did)
    assert d_rec2["profile_transition"] == "idle"
    assert d_rec2["output_ready"] is True
    db.db.close()


def test_find_profile_index_skips_unavailable_and_prefers_msbc():
    info = {
        "params": {
            "EnumProfile": [
                {"name": "headset-head-unit-cvsd", "index": 1, "available": "yes"},
                {"name": "headset-head-unit-msbc", "index": 2, "available": "yes"},
                {"name": "headset-head-unit-lc3-swb", "index": 3, "available": "no"},
                {"name": "a2dp-sink", "index": 4, "available": "yes"},
            ]
        }
    }
    assert _find_profile_index(info, HFP_PROFILE) == 2
    assert _find_profile_index(info, A2DP_PROFILE) == 4


async def test_delete_during_restore_does_not_resurrect_device(tmp_path):
    """P1 #2: Deleting a device while _restore_after_transition runs never re-inserts it."""
    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "d9_del_race.sqlite")
    radio = FakeDeviceRadio()
    cap = FakeAudioInputBackend()
    prof = FakeProfileBackend()
    radio.devices[(ADAPTER_ID, DEV_ADDR)] = {
        "paired": True,
        "connected": True,
        "name": "Del Headset",
        "uuids": [HFP_HF, SINK],
        "battery_available": False,
        "signal_seq": 1,
    }
    svc = Control(
        Runtime(
            db,
            lambda: 100.0,
            radio,
            None,
            devices=radio,
            audio_input=cap,
            profile_switch=prof,
        )
    )
    assert svc.proxy is not None and svc.devices is not None
    await svc.proxy.refresh()
    server = TestServer(svc.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            tok = (await _enroll(client, server, pin, svc))[0]["token"]
            headers = {"Authorization": f"Bearer {tok}"}
            did = await _register_headset(
                client, server, pin, headers, same_headset_switching=True
            )
            prof.profile = HFP_PROFILE
            prof.output_ready = False
            prof.input_ready = True
            svc.devices.profiles.begin_prepare(did)
            svc.devices.profiles.mark_profile_switched(
                did, changed=True, original_profile=A2DP_PROFILE
            )
            entered = asyncio.Event()
            gate = asyncio.Event()
            prof.switch_entered = entered
            prof.switch_gate = gate
            restore_task = svc.devices._spawn_restore(did)
            await asyncio.wait_for(entered.wait(), 1)
            r_del = await client.delete(
                server.make_url(f"/v1/devices/{did}?confirm_shared=true"),
                headers=headers,
                ssl=pin,
            )
            assert r_del.status == 200
            gate.set()
            await asyncio.wait([restore_task], timeout=2)
            row = db.db.execute(
                "SELECT device_id FROM devices WHERE device_id=?", (did,)
            ).fetchone()
            assert row is None
    finally:
        await server.close()
        db.db.close()


async def test_audio_input_lag_exceeded_overflow(tmp_path):
    """Direct regression test for CAPTURE_QUEUE_FRAMES overflow -> lag_exceeded."""
    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "lag.sqlite")
    radio = FakeDeviceRadio()
    cap = FakeAudioInputBackend()
    radio.devices[(ADAPTER_ID, DEV_ADDR)] = {
        "paired": True,
        "connected": True,
        "name": "Lag Headset",
        "uuids": [HFP_HF],
        "battery_available": False,
        "signal_seq": 1,
    }
    svc = Control(
        Runtime(db, lambda: 100.0, radio, None, devices=radio, audio_input=cap)
    )
    assert svc.proxy is not None and svc.devices is not None
    await svc.proxy.refresh()
    server = TestServer(svc.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            tok = (await _enroll(client, server, pin, svc))[0]["token"]
            headers = {"Authorization": f"Bearer {tok}"}
            r_sc = await client.post(
                server.make_url("/v1/scans"),
                json={"adapter_id": ADAPTER_ID, "scope": "devices"},
                headers=headers,
                ssl=pin,
            )
            scan_id = (await r_sc.json())["scan_id"]
            await asyncio.sleep(0.05)
            cand = (
                await (
                    await client.get(
                        server.make_url(f"/v1/scans/{scan_id}"),
                        headers=headers,
                        ssl=pin,
                    )
                ).json()
            )["candidates"][0]
            r_reg = await client.post(
                server.make_url("/v1/devices"),
                json={
                    "request_id": str(uuid4()),
                    "scan_id": scan_id,
                    "candidate_id": cand["candidate_id"],
                    "device_key": DEV_KEY,
                    "adapter_id": ADAPTER_ID,
                    "enabled_features": ["audio_input"],
                    "reconnect_policy": "off",
                },
                headers=headers,
                ssl=pin,
            )
            jid = (await r_reg.json())["job_id"]
            await asyncio.sleep(0.05)
            did = (
                await (
                    await client.get(
                        server.make_url(f"/v1/pairings/{jid}"),
                        headers=headers,
                        ssl=pin,
                    )
                ).json()
            )["device_id"]

            async with client.ws_connect(
                server.make_url("/v1/devices/events"), headers=headers, ssl=pin
            ) as ev_ws:
                await ev_ws.receive_json(timeout=2)  # snapshot
                r_sess = await client.post(
                    server.make_url("/v1/audio-input/sessions"),
                    json={"request_id": str(uuid4()), "device_id": did},
                    headers=headers,
                    ssl=pin,
                )
                sess = await r_sess.json()
                async with client.ws_connect(
                    server.make_url(
                        f"/v1/audio-input/sessions/{sess['session_id']}/stream"
                    ),
                    headers={**headers, STREAM_TOKEN_HEADER: sess["stream_token"]},
                    ssl=pin,
                ):
                    await ev_ws.receive_json(timeout=2)  # started
                    # Flood queue without reading from pcm_ws so CAPTURE_QUEUE_FRAMES overflows.
                    frame = b"\x11" * PCM_FRAME_BYTES
                    for _ in range(CAPTURE_QUEUE_FRAMES + 40):
                        cap.frames.put_nowait(frame)
                    ev1 = await ev_ws.receive_json(timeout=2)
                    ev2 = await ev_ws.receive_json(timeout=2)
                    assert {ev1["type"], ev2["type"]} == {
                        "audio_input.error",
                        "audio_input.stopped",
                    }
                    err_ev = ev1 if ev1["type"] == "audio_input.error" else ev2
                    assert err_ev["data"]["error_code"] == "lag_exceeded"
    finally:
        await server.close()
        db.db.close()


async def test_output_requires_active_a2dp_profile_and_matching_card(monkeypatch):
    from bluadio import profile_switch
    from bluadio.graph import DEVICE, NODE, Graph

    graph = Graph()
    root = "/org/bluez/hci0"
    props = {"api.bluez5.path": root + "/dev_1", "api.bluez5.address": DEV_ADDR}
    params = {}
    sink = {
        "device.id": 1,
        "media.class": "Audio/Sink",
        "node.name": "bt",
        "api.bluez5.profile": A2DP_PROFILE,
        "api.bluez5.address": DEV_ADDR,
    }
    graph.apply(
        [
            {"id": 1, "type": DEVICE, "info": {"props": props, "params": params}},
            {"id": 2, "type": NODE, "info": {"props": sink}},
        ]
    )

    async def snapshot():
        return graph

    monkeypatch.setattr(profile_switch, "snapshot", snapshot)
    backend = profile_switch.PipeWireProfileBackend(lambda _: root)
    missing = await backend.current_profile(ADAPTER_ID, DEV_ADDR)
    assert missing["profile"] is None and not missing["output_ready"]
    for name in (
        HFP_PROFILE,
        "off",
        A2DP_PROFILE,
        "a2dp-sink-sbc",
        "a2dp-auto-prefer-quality",
    ):
        params["Profile"] = [{"name": name}]
        current = await backend.current_profile(ADAPTER_ID, DEV_ADDR)
        assert current["output_ready"] == (name not in (HFP_PROFILE, "off"))

    # A stale sink still names the headset but belongs to another card.
    graph.apply(
        [
            {
                "id": 3,
                "type": DEVICE,
                "info": {
                    "props": {
                        "api.bluez5.path": root + "/dev_2",
                        "api.bluez5.address": "00:00:00:00:00:02",
                    }
                },
            }
        ]
    )
    sink["device.id"] = 3
    assert graph.sink(root, DEV_ADDR) is not None
    assert not (await backend.current_profile(ADAPTER_ID, DEV_ADDR))["output_ready"]


def test_recovery_remains_available_without_capture_tool(monkeypatch):
    from bluadio import cli

    monkeypatch.setattr(
        cli.shutil, "which", lambda tool: None if tool == "pw-cat" else tool
    )
    capture, recovery = cli._headset_backends(FakeDeviceRadio())
    assert capture is None
    assert recovery is not None
