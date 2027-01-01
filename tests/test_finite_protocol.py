"""Lease-bound headset switching never replays or follows another owner."""

import asyncio

import pytest
from test_audio_input import FakeAudioInputBackend
from test_devices import FakeDeviceRadio
from test_profile_recovery import FakeProfileBackend
from test_proxy import command, lab, register, uid  # noqa: F401

# ruff: noqa: F811
from bluadio.devices import DeviceManager, _DeviceRecord
from bluadio.ledger import Fault


@pytest.fixture
async def finite(lab):
    x = await lab()
    proxy = x.p
    grant = await register(x)
    proxy.acquire(grant, x.controller)
    did, epoch = uid(), uid()
    radio = FakeDeviceRadio()
    manager = DeviceManager(
        x.db.identity(),
        x.db,
        radio,
        lambda: x.clock[0],
        audio_input_backend=FakeAudioInputBackend(),
        profile_backend=FakeProfileBackend(),
        is_adapter_busy=lambda _: True,
        is_speaker_playing=lambda _: True,
    )
    rec = _DeviceRecord(
        did,
        grant["device_key"],
        "onboard",
        "12:34:56:78:90:AB",
        grant["speaker_id"],
        False,
        1,
        "Headset",
        None,
        ["audio_input"],
        "off",
        [],
        same_headset_switching=True,
        connected=True,
        connection_epoch=epoch,
        capabilities=["audio_input", "audio_output"],
    )
    manager._records[did] = rec
    manager.profiles.mark_restored(did, output_ready=True)
    proxy.finite_device_valid = manager.finite_device_valid
    proxy.finite_device_for_lease = manager.finite_device_for_lease
    proxy.finite_revoke = manager.revoke_finite_capture
    manager.finite_capture_valid = proxy.finite_valid
    manager.finite_capture_admit = proxy.finite_capture_admit
    manager.finite_capture_created = proxy.finite_capture_created
    manager.finite_capture_finalized = proxy.finite_capture_finalized
    radio_audio = x.radio
    calls = []

    async def suspend(sid, valid):
        assert valid()
        calls.append("suspend")
        return 1.25

    async def restore(sid, adapter, address, valid, report):
        assert valid()
        calls.append("restore")
        return {"playback": "paused"}

    async def audio_command(sid, adapter, address, cmd, args, valid, report):
        assert valid()
        calls.append(cmd)
        return {"playback": "playing" if cmd in ("play_url", "resume") else "paused"}

    radio_audio.suspend_finite = suspend
    radio_audio.restore_finite = restore
    radio_audio.finite_ready = lambda _sid: True
    radio_audio.command = audio_command
    radio_audio.suspended_finite = {}
    radio_audio.active = {grant["speaker_id"]: object()}
    start = command(grant)
    start["args"]["finite_headset"] = True
    proxy.command(grant["speaker_id"], start)
    await proxy.work[grant["lease_id"]]
    proxy.speakers[grant["speaker_id"]]["playback"] = "paused"
    yield x, grant, manager, did, epoch, calls
    await manager.stop()


async def suspend_and_capture(finite, *, resume_after=True):
    x, grant, manager, did, epoch, calls = finite
    body = command(grant, 2, "finite_suspend")
    body["args"] = {
        "device_id": did,
        "connection_epoch": epoch,
        "resume_after": resume_after,
        "expected_command_seq": 1,
        "play_request_id": x.p.playing[grant["lease_id"]],
    }
    x.p.command(grant["speaker_id"], body)
    await x.p.work[grant["lease_id"]]
    assert x.p.book.request(body["request_id"])["status"] == "succeeded"
    proof = {
        "lease_id": grant["lease_id"],
        "generation": grant["generation"],
        "command_seq": 2,
    }
    capture = await manager.create_audio_input_session(
        {
            "request_id": uid(),
            "device_id": did,
            "same_headset": True,
            "pause_confirmed": True,
            "playback_lease": proof,
        }
    )
    return proof, capture


async def test_superseding_command_immediately_revokes_capture(finite):
    x, grant, manager, did, epoch, calls = finite
    proof, capture = await suspend_and_capture(finite)
    assert manager._is_audio_input_valid(did, epoch)
    session = manager.audio_input._sessions[capture["session_id"]]
    session.state = "capturing"
    body = command(grant, 3, "volume_set")
    body["args"] = {"volume": 0.2}
    x.p.command(grant["speaker_id"], body)
    assert session.stop_event.is_set()
    manager.audio_input._finalize(session, "owner_changed")
    assert manager.audio_input.device_status(did)["state"] == "idle"
    assert not x.p.finite_valid(proof, manager.get_device(did))
    await x.p.work[grant["lease_id"]]
    assert (await manager.stop_audio_input_session(capture["session_id"]))[
        "status"
    ] == "stopped"
    assert "restore" not in calls and "resume" not in calls


async def test_finish_waits_for_output_and_confirms_announcement_before_resume(finite):
    x, grant, manager, did, epoch, calls = finite
    proof, capture = await suspend_and_capture(finite)
    finish = command(grant, 3, "finite_finish")
    finish["args"] = {
        "suspend_seq": 2,
        "url": "https://ha.example/response",
        "resume": True,
    }
    with pytest.raises(Fault):
        x.p.command(grant["speaker_id"], finish)
    await manager.stop_audio_input_session(capture["session_id"])
    async with asyncio.timeout(3):
        while manager.profiles.get(did).state != "idle":
            await asyncio.sleep(0.01)
    with pytest.raises(Fault):
        await manager.create_audio_input_session(
            {
                "request_id": uid(),
                "device_id": did,
                "same_headset": True,
                "pause_confirmed": True,
                "playback_lease": proof,
            }
        )
    mismatch = {
        **finish,
        "request_id": uid(),
        "args": {**finish["args"], "resume": False},
    }
    with pytest.raises(Fault):
        x.p.command(grant["speaker_id"], mismatch)
    receipt = x.p.command(grant["speaker_id"], finish)
    await x.p.work[grant["lease_id"]]
    assert x.p.book.request(finish["request_id"])["status"] == "succeeded"
    assert calls[-3:] == ["restore", "announce", "resume"]
    assert x.p.command(grant["speaker_id"], finish) == receipt
    assert calls.count("resume") == 1


async def test_suspension_rejects_stale_observed_track(finite):
    x, grant, manager, did, epoch, calls = finite
    body = command(grant, 2, "finite_suspend")
    body["args"] = {
        "device_id": did,
        "connection_epoch": epoch,
        "resume_after": True,
        "expected_command_seq": 1,
        "play_request_id": uid(),
    }
    with pytest.raises(Fault, match="stale_command"):
        x.p.command(grant["speaker_id"], body)
    assert "suspend" not in calls
    assert x.p.book.request(body["request_id"]) is None


async def test_user_control_during_response_cancels_automatic_resume(finite):
    x, grant, manager, did, epoch, calls = finite
    proof, capture = await suspend_and_capture(finite)
    await manager.stop_audio_input_session(capture["session_id"])
    async with asyncio.timeout(3):
        while manager.profiles.get(did).state != "idle":
            await asyncio.sleep(0.01)
    entered = asyncio.Event()
    prior = x.radio.command

    async def controlled(sid, adapter, address, name, args, valid, report):
        if name == "announce":
            entered.set()
            await asyncio.Event().wait()
        return await prior(sid, adapter, address, name, args, valid, report)

    x.radio.command = controlled
    finish = command(grant, 3, "finite_finish")
    finish["args"] = {
        "suspend_seq": 2,
        "url": "https://ha.example/response",
        "resume": True,
    }
    x.p.command(grant["speaker_id"], finish)
    task = x.p.work[grant["lease_id"]]
    await asyncio.wait_for(entered.wait(), 2)
    other = command(grant, 4, "volume_set")
    other["args"] = {"volume": 0.3}
    x.p.command(grant["speaker_id"], other)
    other_task = x.p.work[grant["lease_id"]]
    await asyncio.gather(task, other_task, return_exceptions=True)
    assert x.p.book.request(finish["request_id"])["status"] == "cancelled"
    assert "resume" not in calls
    assert not x.p.finite_holds


async def test_wrong_generation_never_starts_capture(finite):
    x, grant, manager, did, epoch, calls = finite
    body = command(grant, 2, "finite_suspend")
    body["args"] = {
        "device_id": did,
        "connection_epoch": epoch,
        "resume_after": True,
        "expected_command_seq": 1,
        "play_request_id": x.p.playing[grant["lease_id"]],
    }
    x.p.command(grant["speaker_id"], body)
    await x.p.work[grant["lease_id"]]
    with pytest.raises(Fault):
        await manager.create_audio_input_session(
            {
                "request_id": uid(),
                "device_id": did,
                "same_headset": True,
                "pause_confirmed": True,
                "playback_lease": {
                    "lease_id": grant["lease_id"],
                    "generation": grant["generation"] + 1,
                    "command_seq": 2,
                },
            }
        )
    assert manager.audio_input.device_status(did)["state"] == "idle"
    assert manager.profile_backend.calls == []


async def test_failed_announcement_never_resumes(finite):
    x, grant, manager, did, epoch, calls = finite
    _, capture = await suspend_and_capture(finite)
    await manager.stop_audio_input_session(capture["session_id"])
    async with asyncio.timeout(3):
        while manager.profiles.get(did).state != "idle":
            await asyncio.sleep(0.01)
    prior = x.radio.command

    async def fail_announcement(sid, adapter, address, name, args, valid, report):
        if name == "announce":
            raise Fault("playback_failed")
        return await prior(sid, adapter, address, name, args, valid, report)

    x.radio.command = fail_announcement
    finish = command(grant, 3, "finite_finish")
    finish["args"] = {
        "suspend_seq": 2,
        "url": "https://ha.example/response",
        "resume": True,
    }
    x.p.command(grant["speaker_id"], finish)
    task = x.p.work[grant["lease_id"]]
    await task
    assert x.p.book.request(finish["request_id"])["status"] == "failed"
    assert "resume" not in calls


async def test_opt_in_does_not_block_playback_when_device_is_not_ready(finite):
    x, grant, manager, did, epoch, calls = finite
    manager.profiles.reset_idle(did, output_ready=False)
    observed = []
    prior = x.radio.command

    async def observe(sid, adapter, address, name, args, valid, report):
        if name == "play_url":
            observed.append(dict(args))
        return await prior(sid, adapter, address, name, args, valid, report)

    x.radio.command = observe
    body = command(grant, 2, "play_url")
    body["args"]["finite_headset"] = True
    x.p.command(grant["speaker_id"], body)
    await x.p.work[grant["lease_id"]]
    assert x.p.book.request(body["request_id"])["status"] == "succeeded"
    assert len(observed) == 1 and "retain_finite_source" not in observed[0]


async def test_capability_requires_capture_profile_and_player_backends(
    finite, monkeypatch
):
    from dataclasses import replace

    from bluadio.api import Control

    x, grant, manager, did, epoch, calls = finite
    monkeypatch.setattr("bluadio.api.version", lambda _: "0.13.0")
    runtime = replace(
        x.p.runtime,
        devices=manager.backend,
        audio_input=manager.audio_input_backend,
        profile_switch=manager.profile_backend,
    )
    supported = Control(runtime)
    assert "finite_headset_resume" in supported.state()["capabilities"]
    missing = Control(replace(runtime, audio_input=None))
    assert "finite_headset_resume" not in missing.state()["capabilities"]
    monkeypatch.setattr(x.radio, "finite_ready", None)
    missing_ready = Control(runtime)
    assert "finite_headset_resume" not in missing_ready.state()["capabilities"]
    await missing_ready.devices.stop()
    await missing_ready.proxy.stop()
    await supported.devices.stop()
    await missing.devices.stop()
    await supported.proxy.stop()
    await missing.proxy.stop()


async def test_previously_paused_track_stays_paused(finite):
    x, grant, manager, did, epoch, calls = finite
    _, capture = await suspend_and_capture(finite, resume_after=False)
    await manager.stop_audio_input_session(capture["session_id"])
    async with asyncio.timeout(3):
        while manager.profiles.get(did).state != "idle":
            await asyncio.sleep(0.01)
    finish = command(grant, 3, "finite_finish")
    finish["args"] = {
        "suspend_seq": 2,
        "url": "https://ha.example/response",
        "resume": False,
    }
    x.p.command(grant["speaker_id"], finish)
    await x.p.work[grant["lease_id"]]
    assert x.p.book.request(finish["request_id"])["status"] == "succeeded"
    assert calls[-2:] == ["restore", "announce"]
    assert "resume" not in calls


async def test_reconnected_headset_cannot_finish_previous_capture(finite):
    x, grant, manager, did, epoch, calls = finite
    _, capture = await suspend_and_capture(finite)
    await manager.stop_audio_input_session(capture["session_id"])
    async with asyncio.timeout(3):
        while manager.profiles.get(did).state != "idle":
            await asyncio.sleep(0.01)
    manager._records[did].connection_epoch = uid()
    finish = command(grant, 3, "finite_finish")
    finish["args"] = {
        "suspend_seq": 2,
        "url": "https://ha.example/response",
        "resume": True,
    }
    with pytest.raises(Fault):
        x.p.command(grant["speaker_id"], finish)
    assert not {"restore", "announce", "resume"}.intersection(calls)
