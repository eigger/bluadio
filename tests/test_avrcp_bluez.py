"""Private dbus-daemon tests for BlueZ Media1 MPRIS registration and Volume."""

import asyncio
import hashlib

from dbus_fast import Message, MessageType, Variant
from dbus_fast.aio import MessageBus

from bluadio.avrcp import AvrcpManager
from bluadio.bluez import (
    ADAPTER,
    BLUEZ,
    DEVICE,
    MEDIA,
    MEDIA_CONTROL,
    MPRIS_PATH,
    MPRIS_PLAYER,
    SINK,
    SOURCE,
    BlueZ,
)


def _adapter_id(addr: str) -> str:
    return "bt-" + hashlib.sha256(addr.upper().encode()).hexdigest()[:24]


async def test_bluez_media1_player_and_volume_signals(monkeypatch):
    daemon = await asyncio.create_subprocess_exec(
        "dbus-daemon",
        "--session",
        "--nofork",
        "--print-address=1",
        stdout=asyncio.subprocess.PIPE,
    )
    radio = BlueZ()
    server = None
    server2 = None
    other = None
    events: list[dict] = []
    radio.set_device_observer(events.append)
    try:
        address = (await asyncio.wait_for(daemon.stdout.readline(), 2)).decode().strip()
        monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", address)
        server = await MessageBus(bus_address=address).connect()
        await server.request_name(BLUEZ)
        other = await MessageBus(bus_address=address).connect()
        a_path = "/org/bluez/hci10"
        mpris_path = f"{MPRIS_PATH}/hci10"
        a_addr = "02:00:00:00:00:50"
        aid = _adapter_id(a_addr)
        d_path = a_path + "/dev_02_55_66_77_88_01"
        d_addr = "02:55:66:77:88:01"
        d2_path = a_path + "/dev_02_55_66_77_88_99"
        d2_addr = "02:55:66:77:88:99"
        t_path = d_path + "/fd1"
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
                    "Name": Variant("s", "AVRCP Speaker"),
                    "UUIDs": Variant("as", []),
                    "Paired": Variant("b", True),
                    "Connected": Variant("b", True),
                }
            },
            t_path: {
                MEDIA: {
                    "Device": Variant("o", d_path),
                    "UUID": Variant("s", SOURCE),
                    "State": Variant("s", "idle"),
                    "Volume": Variant("q", 64),
                }
            },
        }
        calls: list[str] = []
        reg_props: list[dict] = []
        unsupported_media = [False]
        inject_remove = [False]

        def handle(msg):
            if msg.message_type != MessageType.METHOD_CALL:
                return None
            calls.append(msg.member)
            if msg.member == "GetManagedObjects":
                if inject_remove[0]:
                    server.send(
                        Message.new_signal(
                            "/",
                            "org.freedesktop.DBus.ObjectManager",
                            "InterfacesRemoved",
                            "oas",
                            [t_path, [MEDIA]],
                        )
                    )
                return Message.new_method_return(msg, "a{oa{sa{sv}}}", [objects])
            if msg.member == "Set":
                assert (
                    msg.path == t_path
                    and msg.interface == "org.freedesktop.DBus.Properties"
                )
                assert msg.body[:2] == [MEDIA, "Volume"]
                assert msg.body[2].signature == "q"
                objects[t_path][MEDIA]["Volume"] = msg.body[2]
                return Message.new_method_return(msg)
            if msg.member == "RegisterPlayer":
                if unsupported_media[0]:
                    return Message.new_error(
                        msg, "org.freedesktop.DBus.Error.UnknownInterface", ""
                    )
                assert msg.body[0] == mpris_path
                reg_props.append({k: v.value for k, v in msg.body[1].items()})
                return Message.new_method_return(msg)
            if msg.member == "UnregisterPlayer":
                assert msg.body[0] == mpris_path
                return Message.new_method_return(msg)
            return Message.new_method_return(msg)

        server.add_message_handler(handle)
        await radio.adapters()

        # Initial snapshot volume recorded.
        snap = radio.avrcp_volume_snapshot(aid, d_addr)
        assert (
            snap is not None and snap["raw_volume"] == 64 and snap["available"] is True
        )

        assert not radio.can_write_device_volume(aid, d_addr)
        objects[t_path][MEDIA]["State"] = Variant("s", "active")
        await radio.adapters()
        assert radio.can_write_device_volume(aid, d_addr)
        assert (
            await radio.write_device_volume(
                aid, d_addr, 47, valid=lambda: True, before_write=lambda: None
            )
            == 47
        )
        assert calls.count("Set") == 1
        assert radio.avrcp_volume_snapshot(aid, d_addr)["raw_volume"] == 47

        # RegisterPlayer / UnregisterPlayer with full capability flags.
        assert await radio.register_avrcp_player(aid) is True
        assert reg_props[-1] == {
            "CanPlay": True,
            "CanPause": True,
            "CanGoNext": True,
            "CanGoPrevious": True,
            "CanControl": True,
            "PlaybackStatus": "Stopped",
            "Identity": "Bluadio",
        }
        assert await radio.register_avrcp_player(aid) is True
        assert calls.count("RegisterPlayer") == 1
        await radio.unregister_avrcp_player(aid)
        assert calls.count("UnregisterPlayer") == 1

        # Graceful False when Media1 is unsupported.
        unsupported_media[0] = True
        assert await radio.register_avrcp_player(aid) is False
        unsupported_media[0] = False

        # Incoming MPRIS Play call rejected while player is inactive.
        assert radio.bus is not None
        client_name = radio.bus.unique_name
        inactive_reply = await server.call(
            Message(
                destination=client_name,
                path=mpris_path,
                interface=MPRIS_PLAYER,
                member="Play",
            )
        )
        assert inactive_reply.message_type == MessageType.ERROR
        assert inactive_reply.error_name == "org.freedesktop.DBus.Error.ServiceUnknown"

        # Register player and verify Properties + non-BlueZ AccessDenied.
        assert await radio.register_avrcp_player(aid) is True
        props_reply = await server.call(
            Message(
                destination=client_name,
                path=mpris_path,
                interface="org.freedesktop.DBus.Properties",
                member="GetAll",
                signature="s",
                body=[MPRIS_PLAYER],
            )
        )
        assert props_reply.message_type == MessageType.METHOD_RETURN
        assert props_reply.body[0]["PlaybackStatus"].value == "Stopped"

        denied_reply = await other.call(
            Message(
                destination=client_name,
                path=mpris_path,
                interface=MPRIS_PLAYER,
                member="Play",
            )
        )
        assert denied_reply.message_type == MessageType.ERROR
        assert denied_reply.error_name == "org.freedesktop.DBus.Error.AccessDenied"

        # 0 active MediaControl1 devices -> verified_source=False.
        events.clear()
        reply = await server.call(
            Message(
                destination=client_name,
                path=mpris_path,
                interface=MPRIS_PLAYER,
                member="Play",
            )
        )
        assert reply.message_type == MessageType.METHOD_RETURN
        cmd_events = [e for e in events if e["type"] == "avrcp_command"]
        assert cmd_events[-1]["command"] == "play"
        assert cmd_events[-1]["verified_source"] is False
        assert cmd_events[-1]["multiple_candidates"] is False
        assert cmd_events[-1]["adapter_id"] == aid

        # 1 active MediaControl1 device -> all 6 commands emit verified_source=True.
        server.send(
            Message.new_signal(
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "InterfacesAdded",
                "oa{sa{sv}}",
                [d_path, {MEDIA_CONTROL: {"Connected": Variant("b", True)}}],
            )
        )
        await asyncio.sleep(0.05)
        events.clear()
        for member, expected_cmd in (
            ("Play", "play"),
            ("Pause", "pause"),
            ("PlayPause", "play_pause"),
            ("Stop", "stop"),
            ("Next", "next"),
            ("Previous", "previous"),
        ):
            r = await server.call(
                Message(
                    destination=client_name,
                    path=mpris_path,
                    interface=MPRIS_PLAYER,
                    member=member,
                )
            )
            assert r.message_type == MessageType.METHOD_RETURN
            cmd = [e for e in events if e["type"] == "avrcp_command"][-1]
            assert cmd["command"] == expected_cmd
            assert cmd["verified_source"] is True
            assert cmd["device_path"] == d_path
            assert cmd["adapter_id"] == aid
            assert cmd["address"] == d_addr

        # 2 active MediaControl1 devices -> verified_source=False, multiple_candidates=True.
        server.send(
            Message.new_signal(
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "InterfacesAdded",
                "oa{sa{sv}}",
                [
                    d2_path,
                    {
                        DEVICE: {
                            "Adapter": Variant("o", a_path),
                            "Address": Variant("s", d2_addr),
                            "Connected": Variant("b", True),
                        },
                        MEDIA_CONTROL: {"Connected": Variant("b", True)},
                    },
                ],
            )
        )
        await asyncio.sleep(0.05)
        events.clear()
        r = await server.call(
            Message(
                destination=client_name,
                path=mpris_path,
                interface=MPRIS_PLAYER,
                member="Next",
            )
        )
        assert r.message_type == MessageType.METHOD_RETURN
        cmd = [e for e in events if e["type"] == "avrcp_command"][-1]
        assert cmd["verified_source"] is False
        assert cmd["multiple_candidates"] is True
        assert cmd["adapter_id"] == aid

        # PlaybackStatus updates broadcast PropertiesChanged and reflect in GetAll.
        status_signals: list[str] = []

        def catch_signal(msg):
            if (
                msg.message_type == MessageType.SIGNAL
                and msg.path == mpris_path
                and msg.member == "PropertiesChanged"
                and msg.body[0] == MPRIS_PLAYER
            ):
                status_signals.append(msg.body[1]["PlaybackStatus"].value)
            return None

        server.add_message_handler(catch_signal)
        await server.call(
            Message(
                destination="org.freedesktop.DBus",
                path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus",
                member="AddMatch",
                signature="s",
                body=[f"type='signal',path='{mpris_path}'"],
            )
        )
        radio.set_avrcp_playback_status(aid, "playing")
        radio.set_avrcp_playback_status(aid, "playing")
        radio.set_avrcp_playback_status(aid, "paused")
        radio.set_avrcp_playback_status(aid, "idle")
        await asyncio.sleep(0.05)
        assert status_signals == ["Playing", "Paused", "Stopped"]
        radio.set_avrcp_playback_status(aid, "playing")
        props_reply = await server.call(
            Message(
                destination=client_name,
                path=mpris_path,
                interface="org.freedesktop.DBus.Properties",
                member="GetAll",
                signature="s",
                body=[MPRIS_PLAYER],
            )
        )
        assert props_reply.body[0]["PlaybackStatus"].value == "Playing"

        # Clean up second MediaControl1 device before volume tests.
        server.send(
            Message.new_signal(
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "InterfacesRemoved",
                "oas",
                [d2_path, [DEVICE, MEDIA_CONTROL]],
            )
        )
        await asyncio.sleep(0.05)

        # Live Volume change to 0 preserved.
        server.send(
            Message.new_signal(
                t_path,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [MEDIA, {"Volume": Variant("q", 0)}, []],
            )
        )
        await asyncio.sleep(0.05)
        vol_events = [e for e in events if e["type"] == "avrcp_volume_changed"]
        assert vol_events[-1]["raw_volume"] == 0 and vol_events[-1]["available"] is True

        # InterfacesRemoved during GetManagedObjects must not be resurrected by snapshot.
        inject_remove[0] = True
        await radio.inspect_device(aid, d_addr)
        await asyncio.sleep(0.05)
        assert radio.avrcp_volume_snapshot(aid, d_addr)["available"] is False

        # Connected=False -> Connected=True -> same Volume emits immediately.
        inject_remove[0] = False
        server.send(
            Message.new_signal(
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "InterfacesAdded",
                "oa{sa{sv}}",
                [
                    t_path,
                    {
                        MEDIA: {
                            "Device": Variant("o", d_path),
                            "UUID": Variant("s", SOURCE),
                            "State": Variant("s", "idle"),
                            "Volume": Variant("q", 80),
                        }
                    },
                ],
            )
        )
        await asyncio.sleep(0.05)
        server.send(
            Message.new_signal(
                d_path,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [DEVICE, {"Connected": Variant("b", False)}, []],
            )
        )
        await asyncio.sleep(0.05)
        events.clear()
        server.send(
            Message.new_signal(
                d_path,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [DEVICE, {"Connected": Variant("b", True)}, []],
            )
        )
        server.send(
            Message.new_signal(
                t_path,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [MEDIA, {"Volume": Variant("q", 80)}, []],
            )
        )
        await asyncio.sleep(0.05)
        vol_events = [e for e in events if e["type"] == "avrcp_volume_changed"]
        assert vol_events and vol_events[-1]["raw_volume"] == 80

        # BlueZ restart clears volumes, avrcp_adapters, and avrcp_uncertain.
        assert await radio.register_avrcp_player(aid) is True
        server.disconnect()
        await asyncio.sleep(0.05)
        server2 = await MessageBus(bus_address=address).connect()
        await server2.request_name(BLUEZ)
        server2.add_message_handler(handle)
        await radio.open()
        assert radio.volumes == {}
        assert radio.avrcp_adapters == set()
        assert radio.avrcp_uncertain == set()

        # P2 #5: malformed/out-of-range Volume preserves prior valid reading.
        await radio.adapters()
        server2.send(
            Message.new_signal(
                t_path,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [MEDIA, {"Volume": Variant("q", 55)}, []],
            )
        )
        await asyncio.sleep(0.05)
        assert radio.avrcp_volume_snapshot(aid, d_addr)["raw_volume"] == 55
        server2.send(
            Message.new_signal(
                t_path,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [MEDIA, {"Volume": Variant("b", True)}, []],
            )
        )
        server2.send(
            Message.new_signal(
                t_path,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [MEDIA, {"Volume": Variant("q", 200)}, []],
            )
        )
        await asyncio.sleep(0.05)
        assert radio.avrcp_volume_snapshot(aid, d_addr)["raw_volume"] == 55

        # P2 #4: Multiple transports — snapshot prefers active /fd2 over tombstoned /fd1.
        t2_path = d_path + "/fd2"
        radio.volumes[t_path] = {
            "device": d_path,
            "raw_volume": None,
            "available": False,
            "seq": 100,
        }
        radio.volumes[t2_path] = {
            "device": d_path,
            "raw_volume": 90,
            "available": True,
            "seq": 101,
        }
        assert radio.avrcp_volume_snapshot(aid, d_addr)["raw_volume"] == 90

        # P1 #3: Untracked InterfacesRemoved(MEDIA) writes tombstone.
        t3_path = d_path + "/fd3"
        server2.send(
            Message.new_signal(
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "InterfacesRemoved",
                "oas",
                [t3_path, [MEDIA]],
            )
        )
        await asyncio.sleep(0.05)
        assert t3_path in radio.volumes
        assert radio.volumes[t3_path]["available"] is False

        # P2 #4: InterfacesRemoved(DEVICE) cleans up matching volume entries.
        server2.send(
            Message.new_signal(
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "InterfacesRemoved",
                "oas",
                [d_path, [DEVICE]],
            )
        )
        await asyncio.sleep(0.05)
        assert not any(r["device"] == d_path for r in radio.volumes.values())
    finally:
        await radio.close()
        if other:
            other.disconnect()
        if server:
            server.disconnect()
        if server2:
            server2.disconnect()
        daemon.terminate()
        await daemon.wait()


async def test_bluez_media1_volume_review_regressions(monkeypatch):
    """PR #48 P2-1, P2-2, and P2-3 MediaTransport1 volume observation regressions."""
    daemon = await asyncio.create_subprocess_exec(
        "dbus-daemon",
        "--session",
        "--nofork",
        "--print-address=1",
        stdout=asyncio.subprocess.PIPE,
    )
    radio = BlueZ()
    server = None
    events: list[dict] = []
    radio.set_device_observer(events.append)
    try:
        address = (await asyncio.wait_for(daemon.stdout.readline(), 2)).decode().strip()
        monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", address)
        server = await MessageBus(bus_address=address).connect()
        await server.request_name(BLUEZ)
        a_path = "/org/bluez/hci11"
        a_addr = "02:00:00:00:00:51"
        aid = _adapter_id(a_addr)
        d_path = a_path + "/dev_02_55_66_77_88_02"
        d_addr = "02:55:66:77:88:02"
        t_a = d_path + "/fd1"
        t_b = d_path + "/fd2"
        t_reuse = d_path + "/fd9"
        objects: dict[str, dict] = {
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
                    "Name": Variant("s", "Vol Reg Speaker"),
                    "UUIDs": Variant("as", []),
                    "Paired": Variant("b", True),
                    "Connected": Variant("b", True),
                }
            },
        }

        def handle(msg):
            if msg.message_type != MessageType.METHOD_CALL:
                return None
            if msg.member == "GetManagedObjects":
                return Message.new_method_return(msg, "a{oa{sa{sv}}}", [objects])
            return Message.new_method_return(msg)

        server.add_message_handler(handle)
        await radio.adapters()

        # P2-1: InterfacesAdded without Volume still records transport metadata
        # so a later PropertiesChanged(Volume=55) is observed.
        events.clear()
        server.send(
            Message.new_signal(
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "InterfacesAdded",
                "oa{sa{sv}}",
                [
                    t_a,
                    {
                        MEDIA: {
                            "Device": Variant("o", d_path),
                            "UUID": Variant("s", SOURCE),
                            "State": Variant("s", "idle"),
                        }
                    },
                ],
            )
        )
        await asyncio.sleep(0.05)
        assert not [e for e in events if e["type"] == "avrcp_volume_changed"]
        snap = radio.avrcp_volume_snapshot(aid, d_addr)
        assert snap is not None and snap["available"] is False

        server.send(
            Message.new_signal(
                t_a,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [MEDIA, {"Volume": Variant("q", 55)}, []],
            )
        )
        await asyncio.sleep(0.05)
        vol_events = [e for e in events if e["type"] == "avrcp_volume_changed"]
        assert len(vol_events) == 1
        assert vol_events[0]["raw_volume"] == 55
        assert vol_events[0]["available"] is True
        snap = radio.avrcp_volume_snapshot(aid, d_addr)
        assert snap is not None and snap["raw_volume"] == 55

        # P2-2: Reusing a tombstoned path with UUID=SINK must never register output volume.
        server.send(
            Message.new_signal(
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "InterfacesAdded",
                "oa{sa{sv}}",
                [
                    t_reuse,
                    {
                        MEDIA: {
                            "Device": Variant("o", d_path),
                            "UUID": Variant("s", SOURCE),
                            "Volume": Variant("q", 30),
                        }
                    },
                ],
            )
        )
        await asyncio.sleep(0.05)
        server.send(
            Message.new_signal(
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "InterfacesRemoved",
                "oas",
                [t_reuse, [MEDIA]],
            )
        )
        await asyncio.sleep(0.05)
        events.clear()
        server.send(
            Message.new_signal(
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "InterfacesAdded",
                "oa{sa{sv}}",
                [
                    t_reuse,
                    {
                        MEDIA: {
                            "Device": Variant("o", d_path),
                            "UUID": Variant("s", SINK),
                            "Volume": Variant("q", 42),
                        }
                    },
                ],
            )
        )
        server.send(
            Message.new_signal(
                t_reuse,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [MEDIA, {"Volume": Variant("q", 43)}, []],
            )
        )
        await asyncio.sleep(0.05)
        assert not [e for e in events if e["type"] == "avrcp_volume_changed"]
        assert radio.avrcp_volume_snapshot(aid, d_addr)["raw_volume"] == 55
        # Also verify GetManagedObjects snapshot (adapters/inspect_device) rejects SINK reuse.
        objects[t_a] = {
            MEDIA: {
                "Device": Variant("o", d_path),
                "UUID": Variant("s", SOURCE),
                "Volume": Variant("q", 55),
            }
        }
        objects[t_reuse] = {
            MEDIA: {
                "Device": Variant("o", d_path),
                "UUID": Variant("s", SINK),
                "Volume": Variant("q", 42),
            }
        }
        await radio.adapters()
        await radio.inspect_device(aid, d_addr)
        await asyncio.sleep(0.05)
        assert not [e for e in events if e["type"] == "avrcp_volume_changed"]
        assert radio.avrcp_volume_snapshot(aid, d_addr)["raw_volume"] == 55
        objects.pop(t_reuse, None)
        objects.pop(t_a, None)

        # P2-3: Removing the newer transport falls back to the surviving transport
        # with a promoted signal_seq accepted by AvrcpController.
        # Reset t_a to volume 15 and clear other entries so only A and B are active.
        radio.volumes.clear()
        events.clear()
        ctrl = AvrcpManager()
        ctrl.on_connected("dev-1", "ep-1")
        server.send(
            Message.new_signal(
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "InterfacesAdded",
                "oa{sa{sv}}",
                [
                    t_a,
                    {
                        MEDIA: {
                            "Device": Variant("o", d_path),
                            "UUID": Variant("s", SOURCE),
                            "Volume": Variant("q", 15),
                        }
                    },
                ],
            )
        )
        await asyncio.sleep(0.05)
        server.send(
            Message.new_signal(
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "InterfacesAdded",
                "oa{sa{sv}}",
                [
                    t_b,
                    {
                        MEDIA: {
                            "Device": Variant("o", d_path),
                            "UUID": Variant("s", SOURCE),
                            "Volume": Variant("q", 90),
                        }
                    },
                ],
            )
        )
        await asyncio.sleep(0.05)
        b_seq = [e for e in events if e["type"] == "avrcp_volume_changed"][-1][
            "signal_seq"
        ]
        server.send(
            Message.new_signal(
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "InterfacesRemoved",
                "oas",
                [t_b, [MEDIA]],
            )
        )
        await asyncio.sleep(0.05)
        vol_events = [e for e in events if e["type"] == "avrcp_volume_changed"]
        assert [e["raw_volume"] for e in vol_events] == [15, 90, 15]
        assert vol_events[-1]["available"] is True
        assert vol_events[-1]["signal_seq"] > b_seq
        for ev in vol_events:
            ctrl.observe_volume(
                "dev-1",
                connection_epoch="ep-1",
                raw_volume=ev["raw_volume"],
                available=ev["available"],
                signal_seq=ev["signal_seq"],
            )
        assert ctrl.get_volume("dev-1")["raw_volume"] == 15
        snap = radio.avrcp_volume_snapshot(aid, d_addr)
        assert snap is not None
        assert snap["raw_volume"] == 15
        assert snap["signal_seq"] == vol_events[-1]["signal_seq"]
    finally:
        await radio.close()
        if server:
            server.disconnect()
        daemon.terminate()
        await daemon.wait()


async def test_volume_write_uses_unique_active_transport_and_reads_actual(monkeypatch):
    from types import SimpleNamespace

    from bluadio.ledger import Fault

    radio = BlueZ()
    radio.owner = ":1.20"
    radio.bus = SimpleNamespace(connected=True)
    radio.paths["adapter"] = "/adapter"
    objects = {
        "/device": {
            DEVICE: {
                "Adapter": Variant("o", "/adapter"),
                "Address": Variant("s", "AA:BB"),
                "Connected": Variant("b", True),
            }
        },
        "/transport": {
            MEDIA: {
                "Device": Variant("o", "/device"),
                "UUID": Variant("s", SOURCE),
                "State": Variant("s", "active"),
                "Volume": Variant("q", 42),
            }
        },
    }
    writes = []

    async def snapshot():
        return objects

    async def call(path, interface, member, sig="", body=None, dest=BLUEZ, limit=None):
        assert path == "/transport" and interface == "org.freedesktop.DBus.Properties"
        assert member == "Set" and sig == "ssv" and dest == ":1.20"
        writes.append(body[2].value)
        objects["/transport"][MEDIA]["Volume"] = Variant("q", 51)
        return []

    radio.devices["/device"] = {
        "Adapter": "/adapter",
        "Address": "AA:BB",
        "Connected": True,
    }
    radio._record_volume(
        "/transport",
        {"Device": "/device", "UUID": SOURCE, "State": "active", "Volume": 42},
        from_added=True,
    )
    monkeypatch.setattr(radio, "objects", snapshot)
    monkeypatch.setattr(radio, "call", call)
    marks = []
    actual = await radio.write_device_volume(
        "adapter",
        "aa:bb",
        50,
        valid=lambda: True,
        before_write=lambda: marks.append("write"),
    )
    assert actual == 51 and writes == [50] and marks == ["write"]
    assert radio.avrcp_volume_snapshot("adapter", "AA:BB")["raw_volume"] == 51
    objects["/other"] = {MEDIA: dict(objects["/transport"][MEDIA])}
    try:
        await radio.write_device_volume(
            "adapter",
            "AA:BB",
            40,
            valid=lambda: True,
            before_write=lambda: marks.append("write"),
        )
        assert False, "ambiguous transport must fail"
    except Fault as exc:
        assert exc.code == "avrcp_unavailable"
    assert writes == [50] and marks == ["write"]
