"""Private dbus-daemon tests for BlueZ Battery1 and general device operations."""

import asyncio
import hashlib

import pytest
from dbus_fast import Message, MessageType, Variant
from dbus_fast.aio import MessageBus

from bluadio.bluez import (
    ADAPTER,
    AGENT,
    BATTERY,
    BATTERY_SERVICE,
    BLUEZ,
    DEVICE,
    BlueZ,
)
from bluadio.ledger import Fault


def _adapter_id(addr: str) -> str:
    return "bt-" + hashlib.sha256(addr.upper().encode()).hexdigest()[:24]


async def test_bluez_battery_signals_invalidation_and_restart(monkeypatch):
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
        a_path = "/org/bluez/hci5"
        a_addr = "02:00:00:00:00:10"
        aid = _adapter_id(a_addr)
        d_path = a_path + "/dev_02_11_22_33_44_55"
        d_addr = "02:11:22:33:44:55"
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
                    "Name": Variant("s", "Headset"),
                    "UUIDs": Variant("as", [BATTERY_SERVICE]),
                    "Paired": Variant("b", True),
                    "Connected": Variant("b", True),
                },
                BATTERY: {
                    "Percentage": Variant("y", 100),
                    "Source": Variant("s", "bluez_battery1"),
                },
            },
        }
        calls: list[str] = []

        def handle(msg):
            if msg.message_type != MessageType.METHOD_CALL:
                return None
            calls.append(msg.member)
            if msg.member == "GetManagedObjects":
                return Message.new_method_return(msg, "a{oa{sa{sv}}}", [objects])
            if msg.member == "Disconnect":
                objects[d_path][DEVICE]["Connected"] = Variant("b", False)
                return Message.new_method_return(msg)
            if msg.member == "RemoveDevice":
                objects.pop(d_path, None)
                return Message.new_method_return(msg)
            return Message.new_method_return(msg)

        server.add_message_handler(handle)
        await radio.adapters()

        snap = radio.device_snapshot(aid, d_addr)
        assert snap is not None
        assert snap["battery_percentage"] == 100
        assert snap["battery_available"] is True

        # Live PropertiesChanged to 0% is preserved
        server.send(
            Message.new_signal(
                d_path,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [BATTERY, {"Percentage": Variant("y", 0)}, []],
            )
        )
        await asyncio.sleep(0.05)
        bat_events = [e for e in events if e["type"] == "battery_changed"]
        assert bat_events[-1]["percentage"] == 0
        assert bat_events[-1]["available"] is True

        # Invalidated Percentage marks unavailable
        server.send(
            Message.new_signal(
                d_path,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [BATTERY, {}, ["Percentage"]],
            )
        )
        await asyncio.sleep(0.05)
        assert events[-1]["type"] == "battery_changed"
        assert events[-1]["available"] is False
        assert events[-1]["percentage"] is None

        # InterfacesRemoved on Battery1 invalidates
        server.send(
            Message.new_signal(
                d_path,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [BATTERY, {"Percentage": Variant("y", 42)}, []],
            )
        )
        await asyncio.sleep(0.05)
        assert radio.device_snapshot(aid, d_addr)["battery_percentage"] == 42
        server.send(
            Message.new_signal(
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "InterfacesRemoved",
                "oas",
                [d_path, [BATTERY]],
            )
        )
        await asyncio.sleep(0.05)
        assert radio.device_snapshot(aid, d_addr)["battery_available"] is False

        # disconnect_device respects can_disconnect_link right before D-Bus Disconnect
        calls.clear()
        assert not await radio.disconnect_device(
            aid, d_addr, can_disconnect_link=lambda: False
        )
        assert "Disconnect" not in calls
        assert await radio.disconnect_device(
            aid, d_addr, can_disconnect_link=lambda: True
        )
        assert "Disconnect" in calls

        # remove_device respects can_remove right before D-Bus RemoveDevice
        calls.clear()
        with pytest.raises(Fault) as exc:
            await radio.remove_device(aid, d_addr, can_remove=lambda: False)
        assert exc.value.code == "shared_device"
        assert "RemoveDevice" not in calls

        # BlueZ restart emits bluez_restarted and clears batteries
        server.disconnect()
        await asyncio.sleep(0.05)
        server2 = await MessageBus(bus_address=address).connect()
        await server2.request_name(BLUEZ)
        server2.add_message_handler(handle)
        await radio.open()
        assert any(e["type"] == "bluez_restarted" for e in events)
        assert radio.batteries == {}
    finally:
        await radio.close()
        if server:
            server.disconnect()
        if server2:
            server2.disconnect()
        daemon.terminate()
        await daemon.wait()


async def test_bluez_live_signal_wins_over_stale_snapshot(monkeypatch):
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
        a_path = "/org/bluez/hci6"
        a_addr = "02:00:00:00:00:20"
        aid = _adapter_id(a_addr)
        d_path = a_path + "/dev_02_22_33_44_55_66"
        d_addr = "02:22:33:44:55:66"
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
                    "Name": Variant("s", "Remote"),
                    "UUIDs": Variant("as", [BATTERY_SERVICE]),
                    "Paired": Variant("b", True),
                    "Connected": Variant("b", True),
                },
                BATTERY: {
                    "Percentage": Variant("y", 88),
                    "Source": Variant("s", "bluez_battery1"),
                },
            },
        }
        inject_live = [False]

        def handle(msg):
            if msg.message_type != MessageType.METHOD_CALL:
                return None
            if msg.member == "GetManagedObjects":
                if inject_live[0]:
                    # Emit live 0% signal while snapshot response is in flight
                    server.send(
                        Message.new_signal(
                            d_path,
                            "org.freedesktop.DBus.Properties",
                            "PropertiesChanged",
                            "sa{sv}as",
                            [BATTERY, {"Percentage": Variant("y", 0)}, []],
                        )
                    )
                return Message.new_method_return(msg, "a{oa{sa{sv}}}", [objects])
            return Message.new_method_return(msg)

        server.add_message_handler(handle)
        await radio.adapters()

        # Now request inspect_device while injecting a live 0% signal during GetManagedObjects
        inject_live[0] = True
        info = await radio.inspect_device(aid, d_addr)
        await asyncio.sleep(0.05)
        assert info is not None
        snap = radio.device_snapshot(aid, d_addr)
        assert snap is not None
        assert snap["battery_percentage"] == 0
    finally:
        await radio.close()
        if server:
            server.disconnect()
        daemon.terminate()
        await daemon.wait()


def test_bluez_device_agent_refuses_pin_and_unapproved_paths():
    radio = BlueZ()
    radio.owner = ":1.9"
    radio.device_allowed["/dev_ok"] = lambda: True

    def msg(path, member, sig="o", body=None):
        return radio.handle(
            Message(
                path=AGENT,
                interface="org.bluez.Agent1",
                member=member,
                sender=":1.9",
                signature=sig,
                body=body or [path],
                serial=1,
            )
        )

    assert (
        msg("/dev_ok", "RequestAuthorization").message_type == MessageType.METHOD_RETURN
    )
    assert (
        msg(
            "/dev_ok", "AuthorizeService", "os", ["/dev_ok", BATTERY_SERVICE]
        ).message_type
        == MessageType.METHOD_RETURN
    )
    assert msg("/dev_other", "RequestAuthorization").message_type == MessageType.ERROR
    assert msg("/dev_ok", "RequestPinCode").message_type == MessageType.ERROR
    assert msg("/dev_ok", "RequestPasskey").message_type == MessageType.ERROR
    radio.device_allowed["/dev_ok"] = lambda: False
    assert msg("/dev_ok", "RequestAuthorization").message_type == MessageType.ERROR


async def test_bluez_battery_tombstone_and_same_pct_reconnect(monkeypatch):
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
        a_path = "/org/bluez/hci8"
        a_addr = "02:00:00:00:00:30"
        aid = _adapter_id(a_addr)
        d_path = a_path + "/dev_02_33_44_55_66_77"
        d_addr = "02:33:44:55:66:77"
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
                    "Name": Variant("s", "Headset"),
                    "UUIDs": Variant("as", [BATTERY_SERVICE]),
                    "Paired": Variant("b", True),
                    "Connected": Variant("b", True),
                },
                BATTERY: {
                    "Percentage": Variant("y", 77),
                    "Source": Variant("s", "bluez_battery1"),
                },
            },
        }
        inject_remove = [False]

        def handle(msg):
            if msg.message_type != MessageType.METHOD_CALL:
                return None
            if msg.member == "GetManagedObjects":
                if inject_remove[0]:
                    server.send(
                        Message.new_signal(
                            "/",
                            "org.freedesktop.DBus.ObjectManager",
                            "InterfacesRemoved",
                            "oas",
                            [d_path, [BATTERY]],
                        )
                    )
                return Message.new_method_return(msg, "a{oa{sa{sv}}}", [objects])
            if msg.member == "DisconnectProfile":
                return Message.new_method_return(msg)
            return Message.new_method_return(msg)

        server.add_message_handler(handle)
        await radio.adapters()
        assert radio.device_snapshot(aid, d_addr)["battery_percentage"] == 77

        # P1-6: InterfacesRemoved during GetManagedObjects must not be resurrected
        inject_remove[0] = True
        await radio.inspect_device(aid, d_addr)
        await asyncio.sleep(0.05)
        assert radio.device_snapshot(aid, d_addr)["battery_available"] is False

        # P1-6: Connected=False -> Connected=True -> same percentage emits immediately
        server.send(
            Message.new_signal(
                d_path,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [BATTERY, {"Percentage": Variant("y", 80)}, []],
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
                d_path,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [BATTERY, {"Percentage": Variant("y", 80)}, []],
            )
        )
        await asyncio.sleep(0.05)
        bat_events = [e for e in events if e["type"] == "battery_changed"]
        assert bat_events and bat_events[-1]["percentage"] == 80

        # P1-1: Shared multi-profile disconnect records last_shared_profile_released
        radio.shared = lambda a, addr: True
        ok = await radio.disconnect(aid, d_addr)
        assert ok is False
        assert (aid, d_addr) in radio.last_shared_profile_released

        # P1-2: bond_shared blocks BlueZ.remove()
        radio.bond_shared = lambda a, addr: True
        with pytest.raises(Fault) as exc_rm:
            await radio.remove(aid, d_addr)
        assert exc_rm.value.code == "shared_device"

        # P1-4: unknown adapter raises Fault, never KeyError
        with pytest.raises(Fault) as exc_ad:
            await radio.remove("bt-missing", d_addr)
        assert exc_ad.value.code == "adapter_unavailable"
    finally:
        await radio.close()
        if server:
            server.disconnect()
        daemon.terminate()
        await daemon.wait()


async def test_bluez_pair_device_cleanup_uses_can_remove(monkeypatch):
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
        a_path = "/org/bluez/hci9"
        a_addr = "02:00:00:00:00:40"
        aid = _adapter_id(a_addr)
        d_path = a_path + "/dev_02_44_55_66_77_88"
        d_addr = "02:44:55:66:77:88"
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
                    "Name": Variant("s", "Temp"),
                    "UUIDs": Variant("as", [BATTERY_SERVICE]),
                    "Paired": Variant("b", False),
                    "Connected": Variant("b", False),
                }
            },
        }
        removed: list[str] = []

        def handle(msg):
            if msg.message_type != MessageType.METHOD_CALL:
                return None
            if msg.member == "GetManagedObjects":
                return Message.new_method_return(msg, "a{oa{sa{sv}}}", [objects])
            if msg.member == "RegisterAgent":
                return Message.new_method_return(msg)
            if msg.member == "Pair":
                # Return success WITHOUT setting Paired=True to trigger post-pair cleanup.
                return Message.new_method_return(msg)
            if msg.member == "RemoveDevice":
                removed.append(msg.body[0])
                return Message.new_method_return(msg)
            return Message.new_method_return(msg)

        server.add_message_handler(handle)
        await radio.adapters()
        # Simulate self-entry in DeviceManager._reg_targets making bond_shared True.
        radio.bond_shared = lambda a, addr: True

        # With can_remove=True (no external owner), cleanup DOES remove the new bond.
        with pytest.raises(Fault) as exc1:
            await radio.pair_device(aid, d_addr, lambda: True, can_remove=lambda: True)
        assert exc1.value.code == "pairing_rejected"
        assert removed == [d_path]

        # With can_remove=False (external owner present), cleanup skips RemoveDevice.
        removed.clear()
        with pytest.raises(Fault) as exc2:
            await radio.pair_device(aid, d_addr, lambda: True, can_remove=lambda: False)
        assert exc2.value.code == "shared_device"
        assert removed == []
    finally:
        await radio.close()
        if server:
            server.disconnect()
        daemon.terminate()
        await daemon.wait()
