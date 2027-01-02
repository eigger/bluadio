"""Tests for S-D5 HID filtering, S-D6 gestures/learning, and scoped PIN pairing."""

import asyncio
import hashlib
import json
from pathlib import Path
from uuid import uuid4

from aiohttp import ClientSession
from aiohttp.test_utils import TestServer
from dbus_fast import Message, MessageType, Variant
from dbus_fast.aio import MessageBus
from test_devices import (
    ADAPTER_ID,
    BATTERY_SERVICE,
    DEV_ADDR,
    DEV_KEY,
    FakeDeviceRadio,
    _enroll,
    _make_ssl,
)

from bluadio.api import Control
from bluadio.bluez import ADAPTER, BLUEZ, DEVICE, HID_CLASSIC, HID_HOGP, SINK, BlueZ
from bluadio.hid import DOUBLE_PRESS_WINDOW_S, LONG_PRESS_S, HidManager
from bluadio.hid_evdev import EV_ABS, EV_KEY, EV_REL
from bluadio.runtime import Database, Runtime


class FakeHidBackend:
    def __init__(self) -> None:
        self.observer = None
        self.approved: list[dict] = []
        self.statuses: dict[str, dict] = {}
        self.rescans = 0
        self.closed = False

    def set_observer(self, callback) -> None:
        self.observer = callback

    def sync_approved(self, devices: list[dict]) -> None:
        self.approved = list(devices)

    def status(self, device_id: str) -> dict:
        return dict(
            self.statuses.get(
                device_id,
                {
                    "state": "connected",
                    "subtype": "keyboard",
                    "permission_state": "ok",
                    "recovery": None,
                },
            )
        )

    def rescan(self) -> None:
        self.rescans += 1

    def close(self) -> None:
        self.closed = True


def _adapter_id(addr: str) -> str:
    return "bt-" + hashlib.sha256(addr.upper().encode()).hexdigest()[:24]


def test_hid_manager_gestures_filters_axis_and_privacy():
    now = [100.0]
    inputs: list[tuple[str, dict]] = []
    learned: list[tuple[str, str, dict]] = []
    hid = HidManager(
        lambda: now[0],
        lambda did, data: inputs.append((did, data)),
        lambda sid, did, data: learned.append((sid, did, data)),
    )
    hid.on_connected("dev-1", "ep-1")
    allow = ["key_f1", "key_playpause", "rel_wheel", "abs_x"]
    gestures = ["key_f1"]

    def send(
        ev_type: int, code: int, value: int, *, epoch="ep-1", avrcp=False, src="avrcp"
    ):
        hid.handle_raw(
            "dev-1",
            connection_epoch=epoch,
            event_type=ev_type,
            code=code,
            value=value,
            abs_range=(-32768, 32767) if ev_type == EV_ABS else None,
            enabled=True,
            input_allowlist=allow,
            gesture_controls=gestures,
            media_input_source=src,
            avrcp_enabled=avrcp,
        )

    # Disallowed key and pointer coordinates dropped
    send(EV_KEY, 30, 1)  # key_a not in allowlist
    send(EV_REL, 0, 100)  # REL_X dropped
    send(EV_REL, 1, -100)  # REL_Y dropped
    assert inputs == []

    # Stale epoch dropped
    send(EV_REL, 8, 1, epoch="old-ep")
    assert inputs == []

    # Mouse wheel scroll_up / scroll_down
    send(EV_REL, 8, 1)
    send(EV_REL, 8, -1)
    assert [d["action"] for _, d in inputs] == ["scroll_up", "scroll_down"]
    inputs.clear()

    # AVRCP/HID media-key dedup: suppressed when avrcp enabled and source == "avrcp"
    send(EV_KEY, 164, 1, avrcp=True, src="avrcp")
    assert inputs == []
    send(EV_KEY, 164, 1, avrcp=True, src="hid")
    assert len(inputs) == 1 and inputs[0][1]["control"] == "key_playpause"
    inputs.clear()

    # Gamepad axis: deadzone, threshold, rate-limit, zero-return
    send(EV_ABS, 0, 1000)  # inside deadzone
    assert inputs == []
    send(EV_ABS, 0, 20000)  # ~0.61 -> emits
    assert len(inputs) == 1 and inputs[0][1]["action"] == "axis"
    send(EV_ABS, 0, 21000)  # small delta < threshold -> suppressed
    assert len(inputs) == 1
    send(EV_ABS, 0, 32767)  # within min interval -> rate-limited
    assert len(inputs) == 1
    now[0] += 0.1
    send(EV_ABS, 0, 32767)
    assert len(inputs) == 2
    send(EV_ABS, 0, 0)  # zero return always delivered
    assert len(inputs) == 3 and inputs[2][1]["value"] == 0.0
    inputs.clear()

    # Gesture: short_press waits for DOUBLE_PRESS_WINDOW_S
    send(EV_KEY, 59, 1)  # key_f1 down
    now[0] += 0.1
    send(EV_KEY, 59, 0)  # key_f1 up
    assert inputs == []
    now[0] += DOUBLE_PRESS_WINDOW_S - 0.05
    hid.tick()
    assert inputs == []
    now[0] += 0.1
    hid.tick()
    assert [d["action"] for _, d in inputs] == ["short_press"]
    inputs.clear()

    # Gesture: double_press never emits premature short_press
    send(EV_KEY, 59, 1)
    now[0] += 0.05
    send(EV_KEY, 59, 0)
    now[0] += 0.1
    send(EV_KEY, 59, 1)
    assert [d["action"] for _, d in inputs] == ["double_press"]
    now[0] += 0.05
    send(EV_KEY, 59, 0)
    now[0] += 1.0
    hid.tick()
    assert [d["action"] for _, d in inputs] == ["double_press"]
    inputs.clear()

    # Gesture: long_press fires once while held and prevents short_press on release
    send(EV_KEY, 59, 1)
    now[0] += LONG_PRESS_S + 0.01
    hid.tick()
    assert [d["action"] for _, d in inputs] == ["long_press"]
    now[0] += 0.1
    send(EV_KEY, 59, 0)
    now[0] += 1.0
    hid.tick()
    assert [d["action"] for _, d in inputs] == ["long_press"]
    inputs.clear()

    # Learn mode suppresses automation and emits ONLY to requester_stream_id
    send(EV_KEY, 59, 1)  # start a gesture hold first
    hid.start_learn("dev-1", requester_stream_id="stream-a", timeout_s=5.0)
    now[0] += 1.0
    hid.tick()  # prior gesture timer was cleared
    assert inputs == []
    send(EV_KEY, 30, 1)  # key_a press captured even though not in allowlist
    assert len(learned) == 1
    assert learned[0][0] == "stream-a"
    assert learned[0][2]["status"] == "captured"
    assert learned[0][2]["control"] == "key_a"
    assert inputs == []
    # Next press does NOT re-capture (single-input learn)
    send(EV_KEY, 31, 1)
    assert len(learned) == 1
    learned.clear()

    # P2 #5: Post-learn key release (value=0) for an allowlisted plain key is suppressed
    allow.append("key_f2")
    hid.start_learn("dev-1", requester_stream_id="stream-a", timeout_s=5.0)
    send(EV_KEY, 60, 1)  # key_f2 press captured
    assert len(learned) == 1 and learned[0][2]["control"] == "key_f2"
    send(EV_KEY, 60, 0)  # matching release suppressed (no unmatched release)
    assert inputs == []
    send(EV_KEY, 60, 1)  # subsequent normal press works again
    send(EV_KEY, 60, 0)
    assert [d["action"] for _, d in inputs] == ["press", "release"]
    inputs.clear()
    learned.clear()

    # P2 #5: Duplicate value=1 on already-pressed gesture key does not reset long_deadline
    send(EV_KEY, 59, 1)
    now[0] += LONG_PRESS_S + 0.01
    hid.tick()
    assert [d["action"] for _, d in inputs] == ["long_press"]
    send(EV_KEY, 59, 1)  # duplicate press while held must be ignored
    now[0] += LONG_PRESS_S + 0.1
    hid.tick()
    assert [d["action"] for _, d in inputs] == ["long_press"]
    send(EV_KEY, 59, 0)
    now[0] += 1.0
    hid.tick()
    assert [d["action"] for _, d in inputs] == ["long_press"]
    inputs.clear()

    # Learn timeout emits expired only to requester
    hid.start_learn("dev-1", requester_stream_id="stream-b", timeout_s=3.0)
    now[0] += 3.1
    hid.tick()
    assert len(learned) == 1
    assert learned[0][0] == "stream-b"
    assert learned[0][2]["status"] == "expired"
    learned.clear()

    # Disconnect cancels active learn
    hid.start_learn("dev-1", requester_stream_id="stream-c", timeout_s=10.0)
    hid.on_disconnected("dev-1", reason="link_lost")
    assert len(learned) == 1
    assert learned[0][0] == "stream-c"
    assert learned[0][2]["status"] == "cancelled"
    assert learned[0][2]["reason"] == "link_lost"


async def test_hid_api_requester_only_learn_shared_link_and_fixture_parity(tmp_path):
    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "hid_api.sqlite")
    radio = FakeDeviceRadio()
    hid_backend = FakeHidBackend()
    radio.devices[(ADAPTER_ID, DEV_ADDR)] = {
        "paired": True,
        "connected": True,
        "name": "BT Keyboard",
        "uuids": [HID_HOGP, BATTERY_SERVICE],
        "battery_available": False,
        "signal_seq": 1,
    }
    now = [100.0]
    svc = Control(
        Runtime(db, lambda: now[0], radio, None, devices=radio, hid=hid_backend)
    )
    assert svc.proxy is not None and svc.devices is not None
    await svc.proxy.refresh()
    server = TestServer(svc.app())
    await server.start_server(ssl=ctx)
    try:
        async with ClientSession() as client:
            tok = (await _enroll(client, server, pin, svc))[0]["token"]
            headers = {"Authorization": f"Bearer {tok}"}

            # Register HID-only device (BLE HOGP)
            r_scan = await client.post(
                server.make_url("/v1/scans"),
                json={"adapter_id": ADAPTER_ID, "scope": "devices"},
                headers=headers,
                ssl=pin,
            )
            scan_id = (await r_scan.json())["scan_id"]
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
            assert "hid_input" in cand["detected_capabilities"]

            r_reg = await client.post(
                server.make_url("/v1/devices"),
                json={
                    "request_id": str(uuid4()),
                    "scan_id": scan_id,
                    "candidate_id": cand["candidate_id"],
                    "device_key": DEV_KEY,
                    "adapter_id": ADAPTER_ID,
                    "enabled_features": ["hid_input", "battery"],
                    "input_allowlist": ["key_f1", "key_playpause"],
                    "gesture_controls": ["key_f1"],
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

            assert svc.devices.get_device(did)["pointer_interval_ms"] == 250
            for interval in (99, 5001, True, 250.0, 100):
                response = await client.put(
                    server.make_url(f"/v1/devices/{did}/config"),
                    json={
                        "request_id": str(uuid4()),
                        "config_revision": svc.devices.get_device(did)[
                            "config_revision"
                        ]
                        + 1,
                        "enabled_features": ["hid_input", "battery"],
                        "reconnect_policy": "off",
                        "pointer_interval_ms": interval,
                        "input_allowlist": ["key_f1", "key_playpause", "rel_motion"],
                    },
                    headers=headers,
                    ssl=pin,
                )
                if interval == 100:
                    assert response.status == 200
                    assert (await response.json())["pointer_interval_ms"] == 100
                else:
                    assert response.status == 422

            # HID-only device holds shared link against idle disconnect,
            # but does NOT occupy an audio adapter lease slot.
            assert svc.devices.is_link_held(ADAPTER_ID, DEV_ADDR) is True
            assert ADAPTER_ID not in svc.devices.busy_adapters()
            assert ADAPTER_ID not in svc.proxy.audio_busy()

            # Fixture parity check for hid & profiles
            fixture = json.loads(Path("tests/fixtures/v1.json").read_text())
            fx_dev = fixture["devices"]["http"]["GET /v1/devices/{device_id}"][
                "response"
            ]
            dev_state = svc.devices.get_device(did)
            assert set(dev_state.keys()) == set(fx_dev.keys())
            assert set(dev_state["hid"].keys()) == set(fx_dev["hid"].keys())
            assert set(dev_state["profiles"].keys()) == set(fx_dev["profiles"].keys())

            svc.devices.observe_hid_raw(
                did,
                connection_epoch=dev_state["connection_epoch"],
                event_type=EV_REL,
                code=0,
                value=123,
            )
            # Two WSS clients: learn requires stream_id and delivers hid.learned ONLY to requester.
            async with (
                client.ws_connect(
                    server.make_url("/v1/devices/events"), headers=headers, ssl=pin
                ) as ws_a,
                client.ws_connect(
                    server.make_url("/v1/devices/events"), headers=headers, ssl=pin
                ) as ws_b,
            ):
                snap_a = await ws_a.receive_json(timeout=2)
                snap_b = await ws_b.receive_json(timeout=2)
                stream_a = snap_a["stream_id"]
                assert snap_b["stream_id"] != stream_a
                now[0] += 0.2
                svc.devices.hid.tick()  # No pre-subscription motion may precede learning.

                r_no_req = await client.post(
                    server.make_url(f"/v1/devices/{did}/learn"),
                    json={"action": "start"},
                    headers=headers,
                    ssl=pin,
                )
                assert r_no_req.status == 409
                assert (await r_no_req.json())["error_code"] == "requester_required"

                r_learn = await client.post(
                    server.make_url(f"/v1/devices/{did}/learn"),
                    json={"action": "start", "stream_id": stream_a, "timeout_s": 10},
                    headers=headers,
                    ssl=pin,
                )
                assert r_learn.status == 200
                assert (await r_learn.json())["status"] == "waiting"

                ep = dev_state["connection_epoch"]
                svc.devices.observe_hid_raw(
                    did, connection_epoch=ep, event_type=EV_KEY, code=60, value=1
                )
                ev_a = await ws_a.receive_json(timeout=2)
                assert ev_a["type"] == "hid.learned"
                assert ev_a["stream_id"] == stream_a
                assert ev_a["data"]["control"] == "key_f2"
                assert ev_a["data"]["status"] == "captured"

                # ws_b receives zero hid.learned events
                svc.devices.observe_hid_raw(
                    did, connection_epoch=ep, event_type=EV_KEY, code=164, value=1
                )
                ev_b = await ws_b.receive_json(timeout=2)
                assert ev_b["type"] == "hid.input"
                assert ev_b["data"]["control"] == "key_playpause"

                for code, value in [(0, 5), (1, -2), (0, 3)]:
                    svc.devices.observe_hid_raw(
                        did,
                        connection_epoch=ep,
                        event_type=EV_REL,
                        code=code,
                        value=value,
                    )
                now[0] += 0.101
                motion = await ws_b.receive_json(timeout=2)
                assert motion["data"]["action"] == "move"
                assert motion["data"]["value"] == {"dx": 8, "dy": -2}

                # Cancel endpoint returns idle when no learn is active
                r_cancel = await client.delete(
                    server.make_url(f"/v1/devices/{did}/learn"),
                    headers=headers,
                    ssl=pin,
                )
                assert r_cancel.status == 200
                assert (await r_cancel.json())["status"] == "idle"

            # Re-check permission_denied surfaced in profile status without raw address
            hid_backend.statuses[did] = {
                "state": "permission_denied",
                "subtype": "keyboard",
                "permission_state": "permission_denied",
                "recovery": "Grant read access via setfacl.",
            }
            dev_denied = svc.devices.get_device(did)
            assert dev_denied["profiles"]["hid_input"] == "permission_denied"
            assert DEV_ADDR not in json.dumps(dev_denied)

            # P2 #6: device_changed without HID UUID preserves hid_input when node is connected
            hid_backend.statuses[did] = {
                "state": "connected",
                "subtype": "keyboard",
                "permission_state": "ok",
                "recovery": None,
            }
            assert radio.observer is not None
            radio.observer(
                {
                    "type": "device_changed",
                    "adapter_id": ADAPTER_ID,
                    "address": DEV_ADDR,
                    "paired": True,
                    "connected": True,
                    "uuids": [BATTERY_SERVICE],
                    "signal_seq": 50,
                }
            )
            assert "hid_input" in svc.devices.get_device(did)["capabilities"]

            # Deleting device removes record and later learn returns 404
            r_del = await client.delete(
                server.make_url(f"/v1/devices/{did}"),
                headers=headers,
                ssl=pin,
            )
            assert r_del.status == 200
            r_after = await client.post(
                server.make_url(f"/v1/devices/{did}/learn"),
                json={"action": "start"},
                headers=headers,
                ssl=pin,
            )
            assert r_after.status == 404
    finally:
        await server.close()
        db.db.close()


async def test_bluez_scoped_display_pin_pairing(monkeypatch, tmp_path):
    """Scoped DisplayOnly agent forwards passkey only for target and never persists PIN."""
    daemon = await asyncio.create_subprocess_exec(
        "dbus-daemon",
        "--session",
        "--nofork",
        "--print-address=1",
        stdout=asyncio.subprocess.PIPE,
    )
    radio = BlueZ()
    server = None
    db = Database(tmp_path / "pin_pair.sqlite")
    try:
        address = (await asyncio.wait_for(daemon.stdout.readline(), 2)).decode().strip()
        monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", address)
        server = await MessageBus(bus_address=address).connect()
        await server.request_name(BLUEZ)
        a_path = "/org/bluez/hci12"
        a_addr = "02:00:00:00:00:60"
        aid = _adapter_id(a_addr)
        d_path = a_path + "/dev_02_77_88_99_00_01"
        other_path = a_path + "/dev_02_77_88_99_00_02"
        d_addr = "02:77:88:99:00:01"
        objects = {
            a_path: {
                ADAPTER: {
                    "Address": Variant("s", a_addr),
                    "Powered": Variant("b", True),
                }
            },
            d_path: {
                DEVICE: {
                    "Adapter": Variant("o", a_path),
                    "Address": Variant("s", d_addr),
                    "Name": Variant("s", "PIN Keyboard"),
                    "UUIDs": Variant("as", [HID_CLASSIC, SINK]),
                    "Paired": Variant("b", False),
                    "Connected": Variant("b", False),
                }
            },
        }
        registered_caps: list[str] = []
        unregistered: list[str] = []
        other_rejected = [False]
        exchange_tasks = []

        def handle(msg):
            if msg.message_type != MessageType.METHOD_CALL:
                return None
            if msg.member == "GetManagedObjects":
                return Message.new_method_return(msg, "a{oa{sa{sv}}}", [objects])
            if msg.member == "RegisterAgent":
                registered_caps.append(msg.body[1])
                agent_path = msg.body[0]
                agent_bus = msg.sender

                async def run_pin_exchange():
                    # Unrelated device DisplayPasskey must be rejected.
                    bad = await server.call(
                        Message(
                            destination=agent_bus,
                            path=agent_path,
                            interface=BLUEZ + ".Agent1",
                            member="DisplayPasskey",
                            signature="ouq",
                            body=[other_path, 999999, 0],
                        )
                    )
                    if bad.message_type == MessageType.ERROR:
                        other_rejected[0] = True
                    # Target device DisplayPasskey forwarded.
                    ok = await server.call(
                        Message(
                            destination=agent_bus,
                            path=agent_path,
                            interface=BLUEZ + ".Agent1",
                            member="DisplayPasskey",
                            signature="ouq",
                            body=[d_path, 12345, 2],
                        )
                    )
                    assert ok.message_type == MessageType.METHOD_RETURN

                exchange_tasks.append(asyncio.create_task(run_pin_exchange()))
                return Message.new_method_return(msg)
            if msg.member == "Pair":

                def finish_pair(_task):
                    objects[d_path][DEVICE]["Paired"] = Variant("b", True)
                    server.send(Message.new_method_return(msg))

                exchange_tasks[0].add_done_callback(finish_pair)
                return True
            if msg.member == "UnregisterAgent":
                unregistered.append(msg.body[0])
                return Message.new_method_return(msg)
            return Message.new_method_return(msg)

        server.add_message_handler(handle)
        await radio.adapters()
        assert radio.adapter_address(aid) == a_addr

        seen_pins: list[tuple[str, int | None]] = []
        made = await radio.pair_device(
            aid,
            d_addr,
            lambda: True,
            on_pin=lambda code, entered: seen_pins.append((code, entered)),
        )
        await exchange_tasks[0]
        assert made is True
        assert registered_caps == ["DisplayOnly"]
        assert unregistered == ["/org/bluadio/agent/pin"]
        assert other_rejected[0] is True
        assert seen_pins == [("012345", 2)]

        # Ensure nothing sensitive was written to SQLite
        dump = "\n".join(db.db.iterdump())
        assert "012345" not in dump
        assert "999999" not in dump
    finally:
        await radio.close()
        if server:
            server.disconnect()
        db.db.close()
        daemon.terminate()
        await daemon.wait()


async def test_display_pin_cancel_wipes_pin_and_blocks_late_callback(tmp_path):
    """P1 #2: DELETE /v1/pairings/{jid} wipes PIN immediately and blocks late callbacks."""
    ctx, pin = _make_ssl(tmp_path)
    db = Database(tmp_path / "pin_cancel.sqlite")
    radio = FakeDeviceRadio()
    radio.devices[(ADAPTER_ID, DEV_ADDR)] = {
        "paired": False,
        "connected": False,
        "name": "PIN Kbd",
        "uuids": [HID_CLASSIC],
        "battery_available": False,
        "signal_seq": 1,
    }
    captured_on_pin = []
    pair_started = asyncio.Event()
    allow_exit = asyncio.Event()

    async def slow_pair(adapter_id, address, valid, *, can_remove=None, on_pin=None):
        assert on_pin is not None
        captured_on_pin.append(on_pin)
        on_pin("482910", 0)
        pair_started.set()
        try:
            await allow_exit.wait()
        except asyncio.CancelledError:
            # Simulate a late DisplayPasskey arriving while cancel settles.
            on_pin("999111", 1)
            raise
        return False

    radio.pair_device = slow_pair  # type: ignore[method-assign]
    svc = Control(Runtime(db, lambda: 100.0, radio, None, devices=radio))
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
            assert radio.scan_obs is not None
            radio.scan_obs(
                {
                    "address": DEV_ADDR,
                    "name": "PIN Kbd",
                    "uuids": [HID_CLASSIC],
                    "paired": False,
                }
            )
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
                    "enabled_features": ["hid_input"],
                    "pairing_mode": "display_pin",
                    "reconnect_policy": "off",
                },
                headers=headers,
                ssl=pin,
            )
            jid = (await r_reg.json())["job_id"]
            await asyncio.wait_for(pair_started.wait(), 1)

            r_get = await client.get(
                server.make_url(f"/v1/pairings/{jid}"),
                headers=headers,
                ssl=pin,
            )
            assert r_get.status == 200
            assert r_get.headers.get("Cache-Control") == "no-store"
            assert (await r_get.json())["pin"] == {"code": "482910", "entered": 0}

            r_del = await client.delete(
                server.make_url(f"/v1/pairings/{jid}"),
                headers=headers,
                ssl=pin,
            )
            assert r_del.status == 200
            body_del = await r_del.json()
            assert "pin" not in body_del
            assert body_del["status"] == "cancelled"

            # Direct late callback must not repopulate ephemeral PIN store.
            captured_on_pin[0]("777666", 3)
            assert "pin" not in (svc.devices.job(jid) or {})
            dump = "\n".join(db.db.iterdump())
            for secret in ("482910", "999111", "777666"):
                assert secret not in dump
    finally:
        allow_exit.set()
        await server.close()
        db.db.close()


async def test_bluez_pin_agent_already_exists_malformed_and_clean_timeout(
    monkeypatch,
):
    """P1 #1, P2 #3, P2 #7: AlreadyExists, DisplayPinCode, malformed args, clean timeout."""
    from bluadio.ledger import Fault

    daemon = await asyncio.create_subprocess_exec(
        "dbus-daemon",
        "--session",
        "--nofork",
        "--print-address=1",
        stdout=asyncio.subprocess.PIPE,
    )
    radio = BlueZ()
    server = None
    try:
        address = (await asyncio.wait_for(daemon.stdout.readline(), 2)).decode().strip()
        monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", address)
        server = await MessageBus(bus_address=address).connect()
        await server.request_name(BLUEZ)
        a_path = "/org/bluez/hci13"
        a_addr = "02:00:00:00:00:61"
        aid = _adapter_id(a_addr)
        d_path = a_path + "/dev_02_77_88_99_00_11"
        d_addr = "02:77:88:99:00:11"
        objects = {
            a_path: {
                ADAPTER: {
                    "Address": Variant("s", a_addr),
                    "Powered": Variant("b", True),
                }
            },
            d_path: {
                DEVICE: {
                    "Adapter": Variant("o", a_path),
                    "Address": Variant("s", d_addr),
                    "Name": Variant("s", "Edge Keyboard"),
                    "UUIDs": Variant("as", [HID_CLASSIC]),
                    "Paired": Variant("b", False),
                    "Connected": Variant("b", False),
                }
            },
        }
        mode = ["already_exists"]
        malformed_rejected = [False, False, False]
        pins_seen: list[tuple[str, int | None]] = []
        exchange_tasks = []

        def handle(msg):
            if msg.message_type != MessageType.METHOD_CALL:
                return None
            if msg.member == "GetManagedObjects":
                return Message.new_method_return(msg, "a{oa{sa{sv}}}", [objects])
            if msg.member == "RegisterAgent":
                agent_path = msg.body[0]
                agent_bus = msg.sender

                async def exchange():
                    # Out-of-range passkey rejected
                    r1 = await server.call(
                        Message(
                            destination=agent_bus,
                            path=agent_path,
                            interface=BLUEZ + ".Agent1",
                            member="DisplayPasskey",
                            signature="ouq",
                            body=[d_path, 1000000, 0],
                        )
                    )
                    malformed_rejected[0] = r1.message_type == MessageType.ERROR
                    # RequestPinCode rejected
                    r2 = await server.call(
                        Message(
                            destination=agent_bus,
                            path=agent_path,
                            interface=BLUEZ + ".Agent1",
                            member="RequestPinCode",
                            signature="o",
                            body=[d_path],
                        )
                    )
                    malformed_rejected[1] = r2.message_type == MessageType.ERROR
                    # Valid DisplayPinCode accepted
                    r3 = await server.call(
                        Message(
                            destination=agent_bus,
                            path=agent_path,
                            interface=BLUEZ + ".Agent1",
                            member="DisplayPinCode",
                            signature="os",
                            body=[d_path, "1234"],
                        )
                    )
                    assert r3.message_type == MessageType.METHOD_RETURN
                    # Non-ASCII DisplayPinCode rejected
                    r4 = await server.call(
                        Message(
                            destination=agent_bus,
                            path=agent_path,
                            interface=BLUEZ + ".Agent1",
                            member="DisplayPinCode",
                            signature="os",
                            body=[d_path, "가나다"],
                        )
                    )
                    malformed_rejected[2] = r4.message_type == MessageType.ERROR

                if mode[0] == "already_exists":
                    exchange_tasks.append(asyncio.create_task(exchange()))
                return Message.new_method_return(msg)
            if msg.member == "Pair":
                if mode[0] == "already_exists":
                    # Keep the agent alive until all simulated BlueZ callbacks finish.
                    def finish_pair(_task):
                        objects[d_path][DEVICE]["Paired"] = Variant("b", True)
                        server.send(
                            Message.new_error(
                                msg, "org.bluez.Error.AlreadyExists", "Already paired"
                            )
                        )

                    exchange_tasks[0].add_done_callback(finish_pair)
                    return True
                if mode[0] == "hang_cancel":
                    # Tell dbus-fast we will reply later (true hung Pair); CancelPairing rejects; device stays unpaired.
                    return True
                return Message.new_method_return(msg)
            if msg.member == "CancelPairing":
                return Message.new_error(
                    msg, "org.bluez.Error.Failed", "Cancel rejected"
                )
            return Message.new_method_return(msg)

        server.add_message_handler(handle)
        await radio.adapters()

        # P2 #3 & P2 #7: AlreadyExists returns False (bond not claimed) + DisplayPinCode & validation
        created = await radio.pair_device(
            aid,
            d_addr,
            lambda: True,
            on_pin=lambda code, entered: pins_seen.append((code, entered)),
        )
        assert created is False
        await exchange_tasks[0]
        assert pins_seen == [("1234", None)]
        assert malformed_rejected == [True, True, True]

        # P1 #1: Hung Pair + rejected CancelPairing with unpaired device raises Fault("timeout"),
        # NOT uncaught TimeoutError (so adapter is not falsely quarantined).
        objects[d_path][DEVICE]["Paired"] = Variant("b", False)
        mode[0] = "hang_cancel"
        try:
            await radio._pair_with_pin_agent(
                aid,
                d_addr,
                d_path,
                asyncio.get_running_loop().time() + 0.15,
                lambda: True,
                None,
                lambda _c, _e: None,
            )
            raise AssertionError("expected Fault('timeout')")
        except Fault as exc:
            assert exc.code == "timeout"

        # Hung Pair + rejected CancelPairing where BlueZ left device Paired=True
        # MUST escalate to TimeoutError so the adapter is quarantined.
        objects[d_path][DEVICE]["Paired"] = Variant("b", True)
        try:
            await radio._pair_with_pin_agent(
                aid,
                d_addr,
                d_path,
                asyncio.get_running_loop().time() + 0.15,
                lambda: True,
                None,
                lambda _c, _e: None,
            )
            raise AssertionError("expected TimeoutError")
        except TimeoutError:
            pass
    finally:
        await radio.close()
        if server:
            server.disconnect()
        daemon.terminate()
        await daemon.wait()


def test_relative_motion_windows_and_revocation():
    now = [0.0]
    events = []
    hid = HidManager(
        lambda: now[0], lambda did, data: events.append(data), lambda *args: None
    )
    hid.on_connected("d", "epoch")

    def move(axis, amount):
        hid.handle_raw(
            "d",
            connection_epoch="epoch",
            event_type=EV_REL,
            code=axis,
            value=amount,
            enabled=True,
            input_allowlist=["rel_motion"],
            gesture_controls=[],
            pointer_interval_ms=250,
        )

    move(0, 4)
    move(0, -1)
    move(1, -8)
    now[0] = 0.249
    hid.tick()
    assert not events
    now[0] = 0.25
    hid.tick()
    assert events[0]["value"] == {"dx": 3, "dy": -8}
    move(0, 1)
    move(0, -1)
    now[0] = 0.5
    hid.tick()
    move(1, 42)
    hid.on_config_changed("d", enabled=True, input_allowlist=[], gesture_controls=[])
    now[0] = 1
    hid.tick()
    move(0, 4)
    hid.on_disconnected("d")
    now[0] = 2
    hid.tick()
    assert len(events) == 1


def test_motion_reset_on_stream_loss_for_all_devices():
    now = [10.0]
    events = []
    hid = HidManager(
        lambda: now[0], lambda did, data: events.append(data), lambda *args: None
    )
    hid.clear_all_pressed()
    for did in ("one", "two"):
        hid.on_connected(did, "epoch")
        hid.handle_raw(
            did,
            connection_epoch="epoch",
            event_type=EV_REL,
            code=0,
            value=9,
            enabled=True,
            input_allowlist=["rel_motion"],
            gesture_controls=[],
        )
    hid.clear_all_pressed()
    now[0] += 1
    hid.tick()
    assert not events


def test_standard_key_approval():
    from bluadio.devices import _allowlist, _gesture_controls
    from bluadio.hid_evdev import KEY_NAMES

    keys = list(KEY_NAMES.values())
    assert len(set(keys)) == len(keys) > 64
    assert KEY_NAMES[2] == "key_1"
    assert KEY_NAMES[79] == "key_kp1"
    assert KEY_NAMES[29] == "key_leftctrl"
    assert _allowlist(keys) == keys
    assert _gesture_controls(keys, keys) == keys
