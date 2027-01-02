"""Unit, HTTP/WSS, and regression tests for AVRCP commands (S-D3) and volume (S-D4)."""

import asyncio
import json
from uuid import uuid4

import pytest
from aiohttp import ClientSession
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
from bluadio.avrcp import AVRCP_COMMANDS, AvrcpManager, quantize_volume
from bluadio.bluez import AVRCP_UUIDS, BATTERY_SERVICE, SINK
from bluadio.ledger import Fault
from bluadio.runtime import Database, Runtime


def test_avrcp_manager_strict_attribution_and_dedup():
    mgr = AvrcpManager()
    mgr.on_connected("d1", "ep-1")
    mgr.on_connected("d2", "ep-2")

    # Even with a single candidate, unverified source produces zero commands.
    ev, changed = mgr.handle_command(
        "d1",
        command="play",
        connection_epoch="ep-1",
        verified_source=False,
    )
    assert ev is None and changed is True
    assert mgr.get_attribution("d1") == ("unknown", "no_device_attribution")

    # Session player conflict -> ambiguous, zero commands.
    ev, changed = mgr.handle_command(
        "d1",
        command="pause",
        connection_epoch="ep-1",
        verified_source=True,
        session_player_conflict=True,
    )
    assert ev is None and changed is True
    assert mgr.get_attribution("d1") == ("ambiguous", "session_player_conflict")

    # Multiple candidates -> ambiguous, zero commands.
    ev, changed = mgr.handle_command(
        "d1",
        command="next",
        connection_epoch="ep-1",
        verified_source=True,
        multiple_candidates=True,
    )
    assert ev is None and changed is True
    assert mgr.get_attribution("d1") == ("ambiguous", "multiple_devices")

    # HID media owner suppresses AVRCP commands.
    ev, changed = mgr.handle_command(
        "d1",
        command="play_pause",
        connection_epoch="ep-1",
        verified_source=True,
        media_input_source="hid",
    )
    assert ev is None and changed is True
    assert mgr.get_attribution("d1") == ("unknown", "hid_media_owner")

    # Verified attribution delivers every supported AVRCP command.
    for cmd in AVRCP_COMMANDS:
        ev, _ = mgr.handle_command(
            "d1",
            command=cmd,
            connection_epoch="ep-1",
            verified_source=True,
        )
        assert ev == {
            "command": cmd,
            "connection_epoch": "ep-1",
            "input_attribution": "verified",
        }
    assert mgr.get_attribution("d1") == ("verified", None)

    # Unsupported command ignored.
    ev, _ = mgr.handle_command(
        "d1",
        command="volume_up",
        connection_epoch="ep-1",
        verified_source=True,
    )
    assert ev is None

    # Stale epoch command discarded.
    ev, _ = mgr.handle_command(
        "d1",
        command="stop",
        connection_epoch="old-epoch",
        verified_source=True,
    )
    assert ev is None


def test_avrcp_volume_echo_mute_order_and_axis_lock():
    mgr = AvrcpManager()
    mgr.on_connected("d1", "ep-1")

    # Writes disabled by default; switching axis to device raises volume_axis_locked.
    assert mgr.get_volume("d1")["write_enabled"] is False
    assert mgr.get_volume("d1")["volume_axis"] == "mpv"
    with pytest.raises(Fault) as exc:
        mgr.can_switch_axis("d1", target_axis="device", effective_volume_preserved=True)
    assert exc.value.code == "volume_axis_locked"

    # Non-finite float rejected by quantize_volume.
    with pytest.raises(Fault) as exc_nan:
        quantize_volume(float("nan"))
    assert exc_nan.value.code == "invalid_argument"

    # Initial valid 0% reading is preserved; bool and out-of-range rejected.
    ev, _ = mgr.observe_volume(
        "d1",
        connection_epoch="ep-1",
        raw_volume=True,
        available=True,
        signal_seq=1,
    )
    assert ev is None
    ev, _ = mgr.observe_volume(
        "d1",
        connection_epoch="ep-1",
        raw_volume=128,
        available=True,
        signal_seq=2,
    )
    assert ev is None
    ev, _ = mgr.observe_volume(
        "d1",
        connection_epoch="ep-1",
        raw_volume=0,
        muted=False,
        available=True,
        signal_seq=3,
    )
    assert ev is not None and ev["raw_volume"] == 0 and ev["available"] is True

    # Echo matching: HA writes 0.5 (quantized 64) and device echoes raw=64 -> suppressed.
    target = quantize_volume(0.5)
    assert target == 64
    mgr.record_outgoing_target("d1", connection_epoch="ep-1", volume=0.5, muted=False)
    ev, _ = mgr.observe_volume(
        "d1",
        connection_epoch="ep-1",
        raw_volume=64,
        muted=False,
        available=True,
        signal_seq=4,
    )
    assert ev is None
    assert mgr.get_volume("d1")["raw_volume"] == 64

    # Physical button press immediately after HA change (different value) is NOT dropped!
    mgr.record_outgoing_target("d1", connection_epoch="ep-1", volume=0.5, muted=False)
    ev, _ = mgr.observe_volume(
        "d1",
        connection_epoch="ep-1",
        raw_volume=70,
        muted=False,
        available=True,
        signal_seq=5,
    )
    assert ev is not None and ev["raw_volume"] == 70 and ev["echo"] is False

    # Mute-only change reflected without changing raw_volume.
    ev, _ = mgr.observe_volume(
        "d1",
        connection_epoch="ep-1",
        raw_volume=70,
        muted=True,
        available=True,
        signal_seq=6,
    )
    assert ev is not None and ev["muted"] is True and ev["raw_volume"] == 70

    # P1 #2 Case A: volume-only write followed immediately by physical mute change is NOT swallowed.
    mgr.record_outgoing_target("d1", connection_epoch="ep-1", volume=70 / 127)
    ev, _ = mgr.observe_volume(
        "d1",
        connection_epoch="ep-1",
        raw_volume=70,
        muted=False,
        available=True,
        signal_seq=7,
    )
    assert ev is not None and ev["muted"] is False and ev["raw_volume"] == 70

    # P1 #2 Case B: mute-only write followed immediately by physical volume change is NOT swallowed.
    mgr.record_outgoing_target("d1", connection_epoch="ep-1", muted=True)
    ev, _ = mgr.observe_volume(
        "d1",
        connection_epoch="ep-1",
        raw_volume=80,
        muted=None,
        available=True,
        signal_seq=8,
    )
    assert ev is not None and ev["raw_volume"] == 80

    # Stale target is cleared when transport becomes unavailable.
    mgr.record_outgoing_target("d1", connection_epoch="ep-1", volume=0.5)
    ev, _ = mgr.observe_volume(
        "d1",
        connection_epoch="ep-1",
        raw_volume=None,
        available=False,
        signal_seq=9,
    )
    assert ev is not None and ev["available"] is False
    ev, _ = mgr.observe_volume(
        "d1",
        connection_epoch="ep-1",
        raw_volume=64,
        available=True,
        signal_seq=10,
    )
    assert ev is not None and ev["raw_volume"] == 64

    # Out-of-order lower signal_seq discarded; latest device value preserved.
    ev, _ = mgr.observe_volume(
        "d1",
        connection_epoch="ep-1",
        raw_volume=10,
        muted=False,
        available=True,
        signal_seq=5,
    )
    assert ev is None
    assert mgr.get_volume("d1")["raw_volume"] == 64

    # Disconnect invalidates volume and discards delayed reports from old epoch.
    inv = mgr.on_disconnected("d1")
    assert inv is not None and inv["available"] is False and inv["raw_volume"] is None
    ev, _ = mgr.observe_volume(
        "d1",
        connection_epoch="ep-1",
        raw_volume=99,
        available=True,
        signal_seq=99,
    )
    assert ev is None


async def test_avrcp_ws_events_swapped_order_and_player_refcount(tmp_path):
    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "avrcp.sqlite")
    radio = FakeDeviceRadio()
    for addr, name in ((DEV_ADDR, "Spk A"), (SPK_ADDR, "Spk B")):
        radio.devices[(ADAPTER_ID, addr)] = {
            "paired": True,
            "connected": True,
            "name": name,
            "uuids": [SINK, BATTERY_SERVICE, AVRCP_UUIDS[1]],
            "battery_available": False,
            "signal_seq": 1,
        }
    svc = Control(Runtime(db, lambda: 100.0, radio, None, devices=radio))
    assert svc.proxy is not None and svc.devices is not None
    await svc.proxy.refresh()
    server = TestServer(svc.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            tok = (await _enroll(client, server, pin, svc))[0]["token"]
            headers = {"Authorization": f"Bearer {tok}"}

            # Scan and register two devices with AVRCP enabled on the same adapter.
            r_sc = await client.post(
                server.make_url("/v1/scans"),
                json={"adapter_id": ADAPTER_ID, "scope": "devices"},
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
            by_key = {c["device_key"]: c for c in cands}

            async def reg(dkey: str) -> str:
                r = await client.post(
                    server.make_url("/v1/devices"),
                    json={
                        "request_id": str(uuid4()),
                        "scan_id": scan_id,
                        "candidate_id": by_key[dkey]["candidate_id"],
                        "device_key": dkey,
                        "adapter_id": ADAPTER_ID,
                        "enabled_features": ["battery", "avrcp"],
                    },
                    headers=headers,
                    ssl=pin,
                )
                jid = (await r.json())["job_id"]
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

            d1 = await reg(DEV_KEY)
            d2 = await reg(SPK_KEY)
            await asyncio.sleep(0.05)

            # Shared Media1.RegisterPlayer called only ONCE for both devices on same adapter.
            reg_calls = [c for c in radio.calls if c[0] == "register_avrcp_player"]
            assert len(reg_calls) == 1

            # Verify contract fixture parity with new AVRCP fields.
            fixture = json.loads(open("tests/fixtures/v1.json").read())
            dev_state = svc.devices.get_device(d1)
            fx_dev = fixture["devices"]["http"]["GET /v1/devices/{device_id}"][
                "response"
            ]
            assert set(dev_state.keys()) == set(fx_dev.keys())
            assert set(dev_state["profiles"].keys()) == set(fx_dev["profiles"].keys())
            assert set(dev_state["avrcp_volume"].keys()) == set(
                fx_dev["avrcp_volume"].keys()
            )
            assert (
                "avrcp"
                in (
                    await (
                        await client.get(
                            server.make_url("/v1/state"), headers=headers, ssl=pin
                        )
                    ).json()
                )["capabilities"]
            )

            async with client.ws_connect(
                server.make_url("/v1/devices/events"), headers=headers, ssl=pin
            ) as ws:
                snap = await ws.receive_json(timeout=2)
                assert snap["type"] == "device.snapshot"

                # D3 regression: unverified button command emits ZERO avrcp.command events
                # and executes ZERO audio/MPV calls.
                assert radio.observer is not None
                radio.observer(
                    {
                        "type": "avrcp_command",
                        "command": "play_pause",
                        "verified_source": False,
                        "signal_seq": 10,
                    }
                )
                await asyncio.sleep(0.05)
                assert svc.devices.get_device(d1)["input_attribution"] == "ambiguous"
                assert svc.devices.get_device(d2)["input_attribution"] == "ambiguous"
                assert not any(
                    c[0] in ("connect_audio", "disconnect_audio") for c in radio.calls
                )

                # Verified command emits avrcp.command on WSS (and no unverified one preceded it).
                ep1 = svc.devices.get_device(d1)["connection_epoch"]
                ev = svc.devices.observe_avrcp_command(
                    d1,
                    command="next",
                    connection_epoch=ep1,
                    verified_source=True,
                )
                assert ev is not None
                seen_cmds = []
                for _ in range(5):
                    msg = await ws.receive_json(timeout=1)
                    if msg["type"] == "avrcp.command":
                        seen_cmds.append((msg["device_id"], msg["data"]["command"]))
                        break
                assert seen_cmds == [(d1, "next")]

                # Physical volume change emits avrcp.volume_changed with 0 extra writes.
                radio.observer(
                    {
                        "type": "avrcp_volume_changed",
                        "adapter_id": ADAPTER_ID,
                        "address": DEV_ADDR,
                        "raw_volume": 70,
                        "available": True,
                        "signal_seq": 20,
                    }
                )
                vol_msg = await ws.receive_json(timeout=2)
                assert vol_msg["type"] == "avrcp.volume_changed"
                assert vol_msg["data"]["raw_volume"] == 70
                assert vol_msg["data"]["echo"] is False

                # DeviceManager record_avrcp_target_volume + observe_avrcp_volume echo filter.
                svc.devices.record_avrcp_target_volume(
                    d1, connection_epoch=ep1, volume=70 / 127
                )
                assert (
                    svc.devices.observe_avrcp_volume(
                        d1,
                        connection_epoch=ep1,
                        raw_volume=70,
                        available=True,
                        signal_seq=21,
                    )
                    is None
                )

            # Switching media_input_source to hid immediately resets attribution.
            r_hid = await client.put(
                server.make_url(f"/v1/devices/{d1}/config"),
                json={
                    "request_id": str(uuid4()),
                    "config_revision": 2,
                    "enabled_features": ["battery", "avrcp"],
                    "reconnect_policy": "off",
                    "media_input_source": "hid",
                },
                headers=headers,
                ssl=pin,
            )
            assert r_hid.status == 200
            d1_hid = await r_hid.json()
            assert d1_hid["input_attribution"] == "unknown"
            assert d1_hid["input_attribution_reason"] == "hid_media_owner"

            # Disabling AVRCP on 1st device keeps MPRIS player registered.
            await client.put(
                server.make_url(f"/v1/devices/{d1}/config"),
                json={
                    "request_id": str(uuid4()),
                    "config_revision": 3,
                    "enabled_features": ["battery"],
                    "reconnect_policy": "off",
                },
                headers=headers,
                ssl=pin,
            )
            await asyncio.sleep(0.05)
            assert not any(c[0] == "unregister_avrcp_player" for c in radio.calls)

            # Disabling AVRCP on 2nd (last) device unregisters MPRIS player for sleep recovery.
            await client.put(
                server.make_url(f"/v1/devices/{d2}/config"),
                json={
                    "request_id": str(uuid4()),
                    "config_revision": 2,
                    "enabled_features": ["battery"],
                    "reconnect_policy": "off",
                },
                headers=headers,
                ssl=pin,
            )
            await asyncio.sleep(0.05)
            unreg_calls = [c for c in radio.calls if c[0] == "unregister_avrcp_player"]
            assert len(unreg_calls) == 1

            # Re-enable AVRCP with in-flight RegisterPlayer failure/timeout,
            # then revoke must STILL call unregister_avrcp_player (P1 #1).
            radio.calls.clear()

            async def flaky_register(aid: str) -> bool:
                radio.calls.append(("register_avrcp_player", aid))
                raise TimeoutError("bluez slow")

            radio.register_avrcp_player = flaky_register  # type: ignore[method-assign]
            await client.put(
                server.make_url(f"/v1/devices/{d2}/config"),
                json={
                    "request_id": str(uuid4()),
                    "config_revision": 3,
                    "enabled_features": ["battery", "avrcp"],
                    "reconnect_policy": "off",
                },
                headers=headers,
                ssl=pin,
            )
            await asyncio.sleep(0.05)
            assert ADAPTER_ID in svc.devices._avrcp_dirty
            failure = svc.devices.get_device(d2)["last_error"]
            assert failure["code"] == "avrcp_unavailable"
            assert failure["at"] > 0
            await svc.devices._sync_avrcp_registration(ADAPTER_ID)
            assert svc.devices.get_device(d2)["last_error"] == failure
            await svc.revoke()
            assert ("unregister_avrcp_player", ADAPTER_ID) in radio.calls
            assert ADAPTER_ID not in svc.devices._avrcp_dirty
    finally:
        await server.close()
        db.db.close()


def test_physical_change_wins_over_delayed_echo_and_previous_connection():
    mgr = AvrcpManager()
    mgr.on_connected("a", "first")
    mgr.on_connected("b", "other")

    def report(raw, seq, muted=False):
        return mgr.observe_volume(
            "a",
            connection_epoch="first",
            raw_volume=raw,
            muted=muted,
            available=True,
            signal_seq=seq,
        )

    report(30, 1)
    mgr.record_outgoing_target("a", connection_epoch="first", volume=60 / 127)
    event, _ = report(42, 3, True)
    assert event and event["muted"] is True
    mgr.finish_write("a", "first", 60)
    assert report(60, 2)[0] is None
    assert mgr.get_volume("a")["raw_volume"] == 42
    assert mgr.get_volume("a")["muted"] is True
    assert not mgr.get_volume("b")["available"]
    mgr.on_connected("a", "second")
    mgr.finish_write("a", "first", 60)
    assert report(60, 4)[0] is None
    assert not mgr.get_volume("a")["available"]
