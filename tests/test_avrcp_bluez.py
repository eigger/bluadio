"""Private dbus-daemon tests for BlueZ Media1 MPRIS registration and Volume."""

import asyncio
import hashlib

from dbus_fast import Message, MessageType, Variant
from dbus_fast.aio import MessageBus

from bluadio.bluez import (
    ADAPTER,
    BLUEZ,
    DEVICE,
    MEDIA,
    MPRIS_PATH,
    MPRIS_PLAYER,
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
    events: list[dict] = []
    radio.set_device_observer(events.append)
    try:
        address = (await asyncio.wait_for(daemon.stdout.readline(), 2)).decode().strip()
        monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", address)
        server = await MessageBus(bus_address=address).connect()
        await server.request_name(BLUEZ)
        a_path = "/org/bluez/hci10"
        a_addr = "02:00:00:00:00:50"
        aid = _adapter_id(a_addr)
        d_path = a_path + "/dev_02_55_66_77_88_01"
        d_addr = "02:55:66:77:88:01"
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
            if msg.member == "RegisterPlayer":
                if unsupported_media[0]:
                    return Message.new_error(
                        msg, "org.freedesktop.DBus.Error.UnknownInterface", ""
                    )
                assert msg.body[0] == MPRIS_PATH
                return Message.new_method_return(msg)
            if msg.member == "UnregisterPlayer":
                assert msg.body[0] == MPRIS_PATH
                return Message.new_method_return(msg)
            return Message.new_method_return(msg)

        server.add_message_handler(handle)
        await radio.adapters()

        # Initial snapshot volume recorded.
        snap = radio.avrcp_volume_snapshot(aid, d_addr)
        assert (
            snap is not None and snap["raw_volume"] == 64 and snap["available"] is True
        )

        # RegisterPlayer / UnregisterPlayer.
        assert await radio.register_avrcp_player(aid) is True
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
                path=MPRIS_PATH,
                interface=MPRIS_PLAYER,
                member="Play",
            )
        )
        assert inactive_reply.message_type == MessageType.ERROR

        # Incoming MPRIS Play call while active replies and emits verified_source=False.
        assert await radio.register_avrcp_player(aid) is True
        props_reply = await server.call(
            Message(
                destination=client_name,
                path=MPRIS_PATH,
                interface="org.freedesktop.DBus.Properties",
                member="GetAll",
                signature="s",
                body=[MPRIS_PLAYER],
            )
        )
        assert props_reply.message_type == MessageType.METHOD_RETURN
        reply = await server.call(
            Message(
                destination=client_name,
                path=MPRIS_PATH,
                interface=MPRIS_PLAYER,
                member="Play",
            )
        )
        assert reply.message_type == MessageType.METHOD_RETURN
        cmd_events = [e for e in events if e["type"] == "avrcp_command"]
        assert cmd_events[-1]["command"] == "play"
        assert cmd_events[-1]["verified_source"] is False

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
        if server:
            server.disconnect()
        if server2:
            server2.disconnect()
        daemon.terminate()
        await daemon.wait()
