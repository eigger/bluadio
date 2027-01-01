"""Tests for the separate BlueZ D-Bus BLE client, filter merging, Agent1, and GATT."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from dbus_fast import Message, MessageType, Variant
from dbus_fast.aio import MessageBus

from bluadio.ble import BleProxy
from bluadio.ble_bluez import (
    BLE_AGENT,
    GATT_CHAR,
    GATT_DESC,
    GATT_SERVICE,
    BleBlueZ,
    _adapter_id,
)
from bluadio.bluez import ADAPTER, BLUEZ, DEVICE, SINK, BlueZ
from bluadio.ledger import Fault
from bluadio.runtime import Database


def test_scoped_ble_agent():
    ble = BleBlueZ()
    ble.owner = ":1.9"
    ble.allowed_agent["/org/bluez/hci0/dev_11_22_33_44_55_66"] = lambda: True

    def req(path, member="RequestAuthorization", sender=":1.9"):
        msg = Message(
            path=BLE_AGENT,
            interface="org.bluez.Agent1",
            member=member,
            sender=sender,
            signature="o",
            body=[path],
            serial=1,
        )
        return ble.handle(msg)

    assert (
        req("/org/bluez/hci0/dev_11_22_33_44_55_66").message_type
        == MessageType.METHOD_RETURN
    )
    assert (
        req("/org/bluez/hci0/dev_11_22_33_44_55_66", "RequestConfirmation").message_type
        == MessageType.METHOD_RETURN
    )
    assert (
        req("/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF").message_type == MessageType.ERROR
    )
    assert (
        req("/org/bluez/hci0/dev_11_22_33_44_55_66", "RequestPinCode").message_type
        == MessageType.ERROR
    )
    assert req("/org/bluez/hci0/dev_11_22_33_44_55_66", sender=":1.8") is None
    ble.allowed_agent["/org/bluez/hci0/dev_11_22_33_44_55_66"] = lambda: False
    assert (
        req("/org/bluez/hci0/dev_11_22_33_44_55_66").message_type == MessageType.ERROR
    )


async def test_shared_device_disconnect_skips_whole_disconnect():
    radio = BlueZ()
    radio.shared = lambda adapter, addr: True
    radio.device = AsyncMock(
        return_value=("/org/bluez/hci0/dev_11_22_33_44_55_66", {"Connected": True})
    )
    radio.call = AsyncMock(return_value=[])
    ok = await radio.disconnect("bt-demo", "11:22:33:44:55:66")
    assert ok is False
    # Only DisconnectProfile(SINK) was called; whole-device Disconnect was blocked.
    assert [c.args[2] for c in radio.call.call_args_list] == ["DisconnectProfile"]


async def test_separate_dbus_coexistence_and_gatt(monkeypatch):
    daemon = await asyncio.create_subprocess_exec(
        "dbus-daemon",
        "--session",
        "--nofork",
        "--print-address=1",
        stdout=asyncio.subprocess.PIPE,
    )
    classic = BlueZ()
    ble = BleBlueZ()
    server = None
    classic_task = None
    try:
        address = (await asyncio.wait_for(daemon.stdout.readline(), 2)).decode().strip()
        assert address.startswith("unix:")
        monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", address)
        server = await MessageBus(bus_address=address).connect()
        await server.request_name(BLUEZ)

        adapter_path = "/org/bluez/hci0"
        adapter_mac = "02:00:00:00:00:01"
        aid = _adapter_id(adapter_mac)
        ble_dev = adapter_path + "/dev_11_22_33_44_55_66"
        speaker_dev = adapter_path + "/dev_AA_BB_CC_DD_EE_FF"
        svc_path = ble_dev + "/service0010"
        char_path = svc_path + "/char0012"
        desc_path = char_path + "/desc0013"

        ble_props = {
            "Adapter": Variant("o", adapter_path),
            "Address": Variant("s", "11:22:33:44:55:66"),
            "AddressType": Variant("s", "public"),
            "Name": Variant("s", "BTHome Sensor"),
            "RSSI": Variant("n", -58),
            "TxPower": Variant("n", 0),
            "UUIDs": Variant("as", ["0000fcd2-0000-1000-8000-00805f9b34fb"]),
            "ServiceData": Variant(
                "a{sv}",
                {
                    "0000fcd2-0000-1000-8000-00805f9b34fb": Variant(
                        "ay", b"\x40\x01\x02"
                    )
                },
            ),
            "ManufacturerData": Variant("a{qv}", {0x004C: Variant("ay", b"\x02\x15")}),
            "Paired": Variant("b", False),
            "Connected": Variant("b", False),
            "ServicesResolved": Variant("b", False),
        }
        speaker_props = {
            "Adapter": Variant("o", adapter_path),
            "Address": Variant("s", "AA:BB:CC:DD:EE:FF"),
            "AddressType": Variant("s", "public"),
            "Name": Variant("s", "Desk Speaker"),
            "RSSI": Variant("n", -42),
            "Class": Variant("u", 0x240404),
            "UUIDs": Variant("as", [SINK]),
            "Paired": Variant("b", True),
            "Connected": Variant("b", False),
        }
        objects = {
            adapter_path: {
                ADAPTER: {
                    "Address": Variant("s", adapter_mac),
                    "Name": Variant("s", "hci0"),
                    "Powered": Variant("b", True),
                    "Roles": Variant("as", ["central", "peripheral"]),
                    "UUIDs": Variant("as", [SINK]),
                }
            },
            ble_dev: {DEVICE: ble_props},
            speaker_dev: {DEVICE: speaker_props},
            svc_path: {
                GATT_SERVICE: {
                    "UUID": Variant("s", "0000180f-0000-1000-8000-00805f9b34fb"),
                    "Device": Variant("o", ble_dev),
                    "Primary": Variant("b", True),
                }
            },
            char_path: {
                GATT_CHAR: {
                    "UUID": Variant("s", "00002a19-0000-1000-8000-00805f9b34fb"),
                    "Service": Variant("o", svc_path),
                    "Flags": Variant(
                        "as", ["read", "write", "write-without-response", "notify"]
                    ),
                    "MTU": Variant("q", 247),
                }
            },
            desc_path: {
                GATT_DESC: {
                    "UUID": Variant("s", "00002902-0000-1000-8000-00805f9b34fb"),
                    "Characteristic": Variant("o", char_path),
                }
            },
        }
        filters = {}
        active_discoveries = set()
        stopped_senders = []
        writes = []
        registered_agents = []
        removed = []

        def handle(msg):
            if msg.message_type != MessageType.METHOD_CALL:
                return None
            if msg.member == "GetManagedObjects":
                return Message.new_method_return(msg, "a{oa{sa{sv}}}", [objects])
            if msg.member == "SetDiscoveryFilter":
                filters[msg.sender] = {k: v.value for k, v in msg.body[0].items()}
                return Message.new_method_return(msg)
            if msg.member == "StartDiscovery":
                active_discoveries.add(msg.sender)
                return Message.new_method_return(msg)
            if msg.member == "StopDiscovery":
                active_discoveries.discard(msg.sender)
                stopped_senders.append(msg.sender)
                return Message.new_method_return(msg)
            if msg.member == "RegisterAgent":
                registered_agents.append(msg.body[0])
                return Message.new_method_return(msg)
            if msg.member == "Connect" and msg.path == ble_dev:
                ble_props["Connected"] = Variant("b", True)
                ble_props["ServicesResolved"] = Variant("b", True)
                return Message.new_method_return(msg)
            if msg.member == "Disconnect" and msg.path == ble_dev:
                ble_props["Connected"] = Variant("b", False)
                return Message.new_method_return(msg)
            if msg.member == "ReadValue":
                return Message.new_method_return(msg, "ay", [b"\x64"])
            if msg.member == "WriteValue":
                opts = {k: v.value for k, v in msg.body[1].items()}
                writes.append((msg.path, bytes(msg.body[0]), opts))
                return Message.new_method_return(msg)
            if msg.member in ("StartNotify", "StopNotify"):
                return Message.new_method_return(msg)
            if msg.member == "Pair" and msg.path == ble_dev:
                ble_props["Paired"] = Variant("b", True)
                return Message.new_method_return(msg)
            if msg.member == "RemoveDevice":
                removed.append(msg.body[0])
                return Message.new_method_return(msg)
            return Message.new_method_return(msg)

        server.add_message_handler(handle)

        # Open Classic and BLE on separate D-Bus connections.
        assert await classic.adapters()
        assert await ble.adapters()
        assert classic.bus is not ble.bus
        assert classic.bus.unique_name != ble.bus.unique_name
        assert ble.supported_scan_modes(aid) == ["active"]

        classic_obs = []
        ble_obs = []
        classic_task = asyncio.create_task(classic.scan(aid, classic_obs.append))
        await asyncio.sleep(0.05)
        await ble.start_scan(aid, "active", ble_obs.append)
        await asyncio.sleep(0.05)

        # Separate discovery filters coexist without overwriting each other.
        assert filters[classic.bus.unique_name]["Transport"] == "bredr"
        assert filters[ble.bus.unique_name]["Transport"] == "le"
        assert filters[ble.bus.unique_name]["DuplicateData"] is True
        assert len(active_discoveries) == 2

        # Send a BLE advertisement update + dual-mode speaker name change.
        server.send(
            Message.new_signal(
                ble_dev,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [DEVICE, {"RSSI": Variant("n", -50)}, []],
            )
        )
        server.send(
            Message.new_signal(
                speaker_dev,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [
                    DEVICE,
                    {
                        "Name": Variant("s", "Desk Speaker LE"),
                        "RSSI": Variant("n", -40),
                    },
                    [],
                ],
            )
        )
        await asyncio.sleep(0.05)

        assert any(o["address"] == "11:22:33:44:55:66" for o in ble_obs)
        bthome = next(o for o in ble_obs if o["address"] == "11:22:33:44:55:66")
        assert (
            bthome["service_data"]["0000fcd2-0000-1000-8000-00805f9b34fb"] == "400102"
        )
        assert bthome["manufacturer_data"]["76"] == "0215"
        assert bthome["raw"] is None
        # Classic observer ignores non-sink BLE-only device.
        assert all(o["address"] != "11:22:33:44:55:66" for o in classic_obs)

        # Stopping BLE discovery leaves Classic discovery active.
        await ble.stop_scan(aid)
        await asyncio.sleep(0.05)
        assert classic.bus.unique_name in active_discoveries
        assert ble.bus.unique_name not in active_discoveries

        # Unsupported passive scan mode is rejected.
        with pytest.raises(Fault) as exc:
            await ble.start_scan(aid, "passive", ble_obs.append)
        assert exc.value.code == "unsupported_scan_mode"

        # Dual-mode device cannot be opened via general Connect.
        with pytest.raises(Fault) as exc:
            await ble.connect(
                aid,
                "AA:BB:CC:DD:EE:FF",
                "public",
                5.0,
                False,
                lambda: None,
                lambda: None,
            )
        assert exc.value.code == "dual_mode_unsupported"

        # Full GATT lifecycle on LE-only device.
        sc_events = []
        notifs = []
        info = await ble.connect(
            aid,
            "11:22:33:44:55:66",
            "public",
            5.0,
            False,
            lambda: None,
            lambda: sc_events.append(True),
        )
        assert info["mtu"] == 247
        assert info["services_resolved"] is True

        tree = await ble.services(aid, "11:22:33:44:55:66")
        assert len(tree) == 1
        ch = tree[0]["characteristics"][0]
        desc = ch["descriptors"][0]
        assert (
            await ble.read(aid, "11:22:33:44:55:66", characteristic_handle=ch["handle"])
            == b"\x64"
        )
        assert (
            await ble.read(aid, "11:22:33:44:55:66", descriptor_handle=desc["handle"])
            == b"\x64"
        )

        await ble.write(
            aid, "11:22:33:44:55:66", b"\x01", True, characteristic_handle=ch["handle"]
        )
        await ble.write(
            aid, "11:22:33:44:55:66", b"\x02", False, characteristic_handle=ch["handle"]
        )
        await ble.write(
            aid,
            "11:22:33:44:55:66",
            b"\x01\x00",
            True,
            descriptor_handle=desc["handle"],
        )
        assert writes[0] == (char_path, b"\x01", {"type": "request"})
        assert writes[1] == (char_path, b"\x02", {"type": "command"})
        assert writes[2] == (desc_path, b"\x01\x00", {})

        await ble.start_notify(
            aid,
            "11:22:33:44:55:66",
            ch["handle"],
            lambda uuid, data: notifs.append((uuid, data)),
        )
        # Clear cache temporarily; notification callback must still fire via path map.
        ble.gatt_cache.pop((aid, "11:22:33:44:55:66"), None)
        server.send(
            Message.new_signal(
                char_path,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [GATT_CHAR, {"Value": Variant("ay", b"\x55")}, []],
            )
        )
        await asyncio.sleep(0.05)
        assert notifs == [("00002a19-0000-1000-8000-00805f9b34fb", b"\x55")]

        # ServicesChanged via InterfacesRemoved invalidates cache.
        await ble.clear_cache(aid, "11:22:33:44:55:66")
        server.send(
            Message.new_signal(
                "/",
                "org.freedesktop.DBus.ObjectManager",
                "InterfacesRemoved",
                "oas",
                [desc_path, [GATT_DESC]],
            )
        )
        await asyncio.sleep(0.05)
        assert sc_events
        assert (aid, "11:22:33:44:55:66") not in ble.gatt_cache

        # Explicit pair registers scoped BLE agent and unpair removes device.
        assert await ble.pair(aid, "11:22:33:44:55:66", lambda: True) is True
        assert BLE_AGENT in registered_agents
        await ble.unpair(aid, "11:22:33:44:55:66")
        assert ble_dev in removed

        await ble.disconnect(aid, "11:22:33:44:55:66")
        assert ble.bus.unique_name in stopped_senders
    finally:
        if classic_task:
            classic_task.cancel()
            await asyncio.gather(classic_task, return_exceptions=True)
        await ble.close()
        await classic.close()
        if server:
            server.disconnect()
        daemon.terminate()
        await daemon.wait()


async def test_r02_and_r03_ownership_and_address_type_validation(monkeypatch):
    daemon = await asyncio.create_subprocess_exec(
        "dbus-daemon",
        "--session",
        "--nofork",
        "--print-address=1",
        stdout=asyncio.subprocess.PIPE,
    )
    ble = BleBlueZ()
    server = None
    try:
        address = (await asyncio.wait_for(daemon.stdout.readline(), 2)).decode().strip()
        monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", address)
        server = await MessageBus(bus_address=address).connect()
        await server.request_name(BLUEZ)

        adapter_path = "/org/bluez/hci0"
        adapter_mac = "02:00:00:00:00:01"
        aid = _adapter_id(adapter_mac)
        ext_dev = adapter_path + "/dev_11_22_33_44_55_01"
        race_dev = adapter_path + "/dev_11_22_33_44_55_02"
        rand_dev = adapter_path + "/dev_11_22_33_44_55_03"
        missing_type_dev = adapter_path + "/dev_11_22_33_44_55_04"

        ext_props = {
            "Adapter": Variant("o", adapter_path),
            "Address": Variant("s", "11:22:33:44:55:01"),
            "AddressType": Variant("s", "public"),
            "Paired": Variant("b", False),
            "Connected": Variant("b", True),
            "ServicesResolved": Variant("b", True),
        }
        race_props = {
            "Adapter": Variant("o", adapter_path),
            "Address": Variant("s", "11:22:33:44:55:02"),
            "AddressType": Variant("s", "public"),
            "Paired": Variant("b", False),
            "Connected": Variant("b", False),
            "ServicesResolved": Variant("b", False),
        }
        rand_props = {
            "Adapter": Variant("o", adapter_path),
            "Address": Variant("s", "11:22:33:44:55:03"),
            "AddressType": Variant("s", "random"),
            "Paired": Variant("b", False),
            "Connected": Variant("b", False),
            "ServicesResolved": Variant("b", False),
        }
        missing_props = {
            "Adapter": Variant("o", adapter_path),
            "Address": Variant("s", "11:22:33:44:55:04"),
            "Paired": Variant("b", False),
            "Connected": Variant("b", False),
            "ServicesResolved": Variant("b", False),
        }
        objects = {
            adapter_path: {
                ADAPTER: {
                    "Address": Variant("s", adapter_mac),
                    "Name": Variant("s", "hci0"),
                    "Powered": Variant("b", True),
                    "Roles": Variant("as", ["central"]),
                }
            },
            ext_dev: {DEVICE: ext_props},
            race_dev: {DEVICE: race_props},
            rand_dev: {DEVICE: rand_props},
            missing_type_dev: {DEVICE: missing_props},
        }
        connect_calls = []
        disconnect_calls = []
        pair_calls = []

        def handle(msg):
            if msg.message_type != MessageType.METHOD_CALL:
                return None
            if msg.member == "GetManagedObjects":
                return Message.new_method_return(msg, "a{oa{sa{sv}}}", [objects])
            if msg.member == "Pair":
                pair_calls.append(msg.path)
                return Message.new_method_return(msg)
            if msg.member == "Connect":
                connect_calls.append(msg.path)
                if msg.path == race_dev:
                    race_props["Connected"] = Variant("b", True)
                    return Message.new_error(
                        msg, "org.bluez.Error.AlreadyConnected", "Already connected"
                    )
                objects[msg.path][DEVICE]["Connected"] = Variant("b", True)
                objects[msg.path][DEVICE]["ServicesResolved"] = Variant("b", True)
                return Message.new_method_return(msg)
            if msg.member == "Disconnect":
                disconnect_calls.append(msg.path)
                objects[msg.path][DEVICE]["Connected"] = Variant("b", False)
                return Message.new_method_return(msg)
            return Message.new_method_return(msg)

        server.add_message_handler(handle)
        await ble.adapters()

        # R02a: Pre-existing external connection refused with busy; never disconnected.
        with pytest.raises(Fault) as exc:
            await ble.connect(
                aid,
                "11:22:33:44:55:01",
                "public",
                5.0,
                False,
                lambda: None,
                lambda: None,
            )
        assert exc.value.code == "busy"
        assert ext_dev not in connect_calls
        await ble.disconnect(aid, "11:22:33:44:55:01")
        assert ext_dev not in disconnect_calls

        # R02b: Race returning AlreadyConnected refused with busy; never disconnected.
        with pytest.raises(Fault) as exc:
            await ble.connect(
                aid,
                "11:22:33:44:55:02",
                "public",
                5.0,
                False,
                lambda: None,
                lambda: None,
            )
        assert exc.value.code == "busy"
        await ble.disconnect(aid, "11:22:33:44:55:02")
        assert race_dev not in disconnect_calls

        # R03a: AddressType mismatch (actual random, requested public) rejected.
        with pytest.raises(Fault) as exc:
            await ble.connect(
                aid,
                "11:22:33:44:55:03",
                "public",
                5.0,
                True,
                lambda: None,
                lambda: None,
            )
        assert exc.value.code == "not_approved"
        assert rand_dev not in connect_calls
        assert rand_dev not in pair_calls

        # R03b: Missing AddressType rejected.
        with pytest.raises(Fault) as exc:
            await ble.connect(
                aid,
                "11:22:33:44:55:04",
                "public",
                5.0,
                True,
                lambda: None,
                lambda: None,
            )
        assert exc.value.code == "not_approved"
        assert missing_type_dev not in connect_calls
        assert missing_type_dev not in pair_calls

        # R03c: Matching AddressType succeeds and is owned/disconnected normally.
        await ble.connect(
            aid, "11:22:33:44:55:03", "random", 5.0, False, lambda: None, lambda: None
        )
        assert rand_dev in connect_calls
        await ble.disconnect(aid, "11:22:33:44:55:03")
        assert rand_dev in disconnect_calls
    finally:
        await ble.close()
        if server:
            server.disconnect()
        daemon.terminate()
        await daemon.wait()


async def test_r10_bluez_connect_skips_dbus_connect_when_valid_becomes_false(
    monkeypatch,
):
    daemon = await asyncio.create_subprocess_exec(
        "dbus-daemon",
        "--session",
        "--nofork",
        "--print-address=1",
        stdout=asyncio.subprocess.PIPE,
    )
    server = None
    ble = BleBlueZ()
    try:
        address = (await asyncio.wait_for(daemon.stdout.readline(), 2)).decode().strip()
        monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", address)
        server = await MessageBus(bus_address=address).connect()
        await server.request_name(BLUEZ)
        adapter_mac = "AA:BB:CC:DD:EE:01"
        adapter_path = "/org/bluez/hci0"
        aid = _adapter_id(adapter_mac)
        dev_path = adapter_path + "/dev_11_22_33_44_55_10"
        pair_dev_path = adapter_path + "/dev_11_22_33_44_55_11"

        objects = {
            adapter_path: {
                ADAPTER: {
                    "Address": Variant("s", adapter_mac),
                    "Name": Variant("s", "hci0"),
                    "Powered": Variant("b", True),
                    "Roles": Variant("as", ["central"]),
                }
            },
            dev_path: {
                DEVICE: {
                    "Adapter": Variant("o", adapter_path),
                    "Address": Variant("s", "11:22:33:44:55:10"),
                    "AddressType": Variant("s", "public"),
                    "Paired": Variant("b", False),
                    "Connected": Variant("b", False),
                    "ServicesResolved": Variant("b", False),
                }
            },
            pair_dev_path: {
                DEVICE: {
                    "Adapter": Variant("o", adapter_path),
                    "Address": Variant("s", "11:22:33:44:55:11"),
                    "AddressType": Variant("s", "public"),
                    "Paired": Variant("b", False),
                    "Connected": Variant("b", False),
                    "ServicesResolved": Variant("b", False),
                }
            },
        }
        connect_calls = []
        is_valid = [True]
        flip_on_objects = [False]
        flip_on_pair = [False]

        def handle(msg):
            if msg.message_type != MessageType.METHOD_CALL:
                return None
            if msg.member == "GetManagedObjects":
                if flip_on_objects[0]:
                    is_valid[0] = False
                return Message.new_method_return(msg, "a{oa{sa{sv}}}", [objects])
            if msg.member == "RegisterAgent":
                return Message.new_method_return(msg)
            if msg.member == "Pair":
                if flip_on_pair[0]:
                    is_valid[0] = False
                return Message.new_method_return(msg)
            if msg.member == "Connect":
                connect_calls.append(msg.path)
                return Message.new_method_return(msg)
            return Message.new_method_return(msg)

        server.add_message_handler(handle)
        await ble.adapters()

        # Case 1: pair=False, valid becomes False during _find_device lookup.
        flip_on_objects[0] = True
        with pytest.raises(Fault) as exc:
            await ble.connect(
                aid,
                "11:22:33:44:55:10",
                "public",
                5.0,
                False,
                lambda: None,
                lambda: None,
                valid=lambda: is_valid[0],
            )
        assert exc.value.code == "stale_handle"
        assert not connect_calls
        assert (aid, "11:22:33:44:55:10") not in ble.owned_connections

        # Case 2: pair=True, valid becomes False during Pair before Device1.Connect.
        flip_on_objects[0] = False
        flip_on_pair[0] = True
        is_valid[0] = True
        with pytest.raises(Fault) as exc:
            await ble.connect(
                aid,
                "11:22:33:44:55:11",
                "public",
                5.0,
                True,
                lambda: None,
                lambda: None,
                valid=lambda: is_valid[0],
            )
        assert exc.value.code == "stale_handle"
        assert not connect_calls
        assert (aid, "11:22:33:44:55:11") not in ble.owned_connections
    finally:
        await ble.close()
        if server:
            server.disconnect()
        daemon.terminate()
        await daemon.wait()


async def test_r11_bluez_disconnect_lookup_fault_keeps_ownership_and_readonly_check(
    monkeypatch,
):
    daemon = await asyncio.create_subprocess_exec(
        "dbus-daemon",
        "--session",
        "--nofork",
        "--print-address=1",
        stdout=asyncio.subprocess.PIPE,
    )
    server = None
    ble = BleBlueZ()
    try:
        address = (await asyncio.wait_for(daemon.stdout.readline(), 2)).decode().strip()
        monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", address)
        server = await MessageBus(bus_address=address).connect()
        await server.request_name(BLUEZ)
        adapter_mac = "AA:BB:CC:DD:EE:01"
        adapter_path = "/org/bluez/hci0"
        aid = _adapter_id(adapter_mac)
        dev_path = adapter_path + "/dev_11_22_33_44_55_20"
        addr = "11:22:33:44:55:20"

        objects = {
            adapter_path: {
                ADAPTER: {
                    "Address": Variant("s", adapter_mac),
                    "Name": Variant("s", "hci0"),
                    "Powered": Variant("b", True),
                    "Roles": Variant("as", ["central"]),
                }
            },
            dev_path: {
                DEVICE: {
                    "Adapter": Variant("o", adapter_path),
                    "Address": Variant("s", addr),
                    "AddressType": Variant("s", "public"),
                    "Paired": Variant("b", False),
                    "Connected": Variant("b", False),
                    "ServicesResolved": Variant("b", False),
                }
            },
        }
        fail_objects = [False]
        disconnect_calls = []

        def handle(msg):
            if msg.message_type != MessageType.METHOD_CALL:
                return None
            if msg.member == "GetManagedObjects":
                if fail_objects[0]:
                    return Message.new_error(
                        msg, "org.bluez.Error.Failed", "Transient D-Bus error"
                    )
                return Message.new_method_return(msg, "a{oa{sa{sv}}}", [objects])
            if msg.member == "Connect":
                objects[dev_path][DEVICE]["Connected"] = Variant("b", True)
                objects[dev_path][DEVICE]["ServicesResolved"] = Variant("b", True)
                return Message.new_method_return(msg)
            if msg.member == "Disconnect":
                disconnect_calls.append(msg.path)
                objects[dev_path][DEVICE]["Connected"] = Variant("b", False)
                return Message.new_method_return(msg)
            return Message.new_method_return(msg)

        server.add_message_handler(handle)
        await ble.adapters()
        await ble.connect(aid, addr, "public", 5.0, False, lambda: None, lambda: None)
        assert (aid, addr) in ble.owned_connections

        # Lookup failure during disconnect must keep ownership and return False.
        fail_objects[0] = True
        assert await ble.disconnect(aid, addr) is False
        assert (aid, addr) in ble.owned_connections
        assert not disconnect_calls

        # Read-only status check returns None when lookup fails.
        assert await ble.is_connected(aid, addr) is None
        assert (aid, addr) in ble.owned_connections

        # When BlueZ recovers and reports Connected=True, ownership remains.
        fail_objects[0] = False
        assert await ble.is_connected(aid, addr) is True
        assert (aid, addr) in ble.owned_connections

        # When BlueZ reports Connected=False, read-only check clears ownership.
        objects[dev_path][DEVICE]["Connected"] = Variant("b", False)
        assert await ble.is_connected(aid, addr) is False
        assert (aid, addr) not in ble.owned_connections

        # When device is genuinely absent from a successful lookup, disconnect returns True.
        ble.owned_connections.add((aid, addr))
        objects.pop(dev_path)
        assert await ble.is_connected(aid, addr) is False
        ble.owned_connections.add((aid, addr))
        assert await ble.disconnect(aid, addr) is True
        assert (aid, addr) not in ble.owned_connections
    finally:
        await ble.close()
        if server:
            server.disconnect()
        daemon.terminate()
        await daemon.wait()


async def test_r19_bluez_scan_uncertain_start_stop_and_external_protection(
    monkeypatch,
):
    daemon = await asyncio.create_subprocess_exec(
        "dbus-daemon",
        "--session",
        "--nofork",
        "--print-address=1",
        stdout=asyncio.subprocess.PIPE,
    )
    server = None
    ble = BleBlueZ()
    try:
        address = (await asyncio.wait_for(daemon.stdout.readline(), 2)).decode().strip()
        monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", address)
        server = await MessageBus(bus_address=address).connect()
        await server.request_name(BLUEZ)
        adapter_mac = "AA:BB:CC:DD:EE:09"
        adapter_path = "/org/bluez/hci0"
        aid = _adapter_id(adapter_mac)
        adapter_props = {
            "Address": Variant("s", adapter_mac),
            "Name": Variant("s", "hci0"),
            "Powered": Variant("b", True),
            "Discovering": Variant("b", False),
            "Roles": Variant("as", ["central"]),
        }
        objects = {adapter_path: {ADAPTER: adapter_props}}
        start_calls: list[str] = []
        stop_calls: list[str] = []
        fail_start_busy = [False]
        fail_start_noreply = [False]
        fail_stop_mode = ["none"]  # "none" | "noreply" | "not_discovering"

        def handle(msg):
            if msg.message_type != MessageType.METHOD_CALL:
                return None
            if msg.member == "GetManagedObjects":
                return Message.new_method_return(msg, "a{oa{sa{sv}}}", [objects])
            if msg.member == "SetDiscoveryFilter":
                return Message.new_method_return(msg)
            if msg.member == "StartDiscovery":
                start_calls.append(msg.sender or "")
                adapter_props["Discovering"] = Variant("b", True)
                if fail_start_busy[0]:
                    adapter_props["Discovering"] = Variant("b", False)
                    return Message.new_error(msg, "org.bluez.Error.InProgress", "Busy")
                if fail_start_noreply[0]:
                    return Message.new_error(
                        msg, "org.freedesktop.DBus.Error.NoReply", "Reply lost"
                    )
                return Message.new_method_return(msg)
            if msg.member == "StopDiscovery":
                stop_calls.append(msg.sender or "")
                if fail_stop_mode[0] == "noreply":
                    return Message.new_error(
                        msg, "org.freedesktop.DBus.Error.NoReply", "Reply lost"
                    )
                if fail_stop_mode[0] == "not_discovering":
                    adapter_props["Discovering"] = Variant("b", False)
                    return Message.new_error(
                        msg, "org.bluez.Error.Failed", "No discovery started"
                    )
                adapter_props["Discovering"] = Variant("b", False)
                return Message.new_method_return(msg)
            return Message.new_method_return(msg)

        server.add_message_handler(handle)
        await ble.adapters()
        obs: list[dict] = []

        # Case A: StartDiscovery executes on BlueZ, reply lost -> uncertain; no repeat start.
        fail_start_noreply[0] = True
        with pytest.raises(TimeoutError):
            await ble.start_scan(aid, "active", obs.append)
        assert aid in ble.scan_uncertain
        assert aid not in ble.scanning
        assert aid not in ble.observers
        assert len(start_calls) == 1

        # Repeating start_scan while uncertain must NOT send StartDiscovery again.
        with pytest.raises(Fault) as exc:
            await ble.start_scan(aid, "active", obs.append)
        assert exc.value.code == "outcome_unknown"
        assert len(start_calls) == 1

        # Read-only status reports Discovering=True and keeps uncertain state.
        assert await ble.is_discovering(aid) is True
        assert aid in ble.scan_uncertain

        # stop_scan sends StopDiscovery for the owned session and clears uncertainty.
        assert await ble.stop_scan(aid) is True
        assert len(stop_calls) == 1
        assert aid not in ble.scan_uncertain
        assert adapter_props["Discovering"].value is False

        # Recovery: subsequent start_scan succeeds.
        fail_start_noreply[0] = False
        await ble.start_scan(aid, "active", obs.append)
        assert aid in ble.scanning
        assert len(start_calls) == 2

        # Case B: StopDiscovery times out -> uncertain; blocks start until recovered.
        fail_stop_mode[0] = "noreply"
        assert await ble.stop_scan(aid) is False
        assert aid in ble.scan_uncertain
        assert aid not in ble.scanning
        with pytest.raises(Fault) as exc:
            await ble.start_scan(aid, "active", obs.append)
        assert exc.value.code == "outcome_unknown"
        assert len(start_calls) == 2
        assert await ble.is_discovering(aid) is True
        assert aid in ble.scan_uncertain

        # Once BlueZ reports Discovering=False, read-only check clears uncertainty.
        adapter_props["Discovering"] = Variant("b", False)
        assert await ble.is_discovering(aid) is False
        assert aid not in ble.scan_uncertain
        await ble.start_scan(aid, "active", obs.append)
        assert aid in ble.scanning
        assert len(start_calls) == 3

        # StopDiscovery returning "No discovery started" while uncertain clears cleanly.
        fail_stop_mode[0] = "noreply"
        assert await ble.stop_scan(aid) is False
        assert aid in ble.scan_uncertain
        fail_stop_mode[0] = "not_discovering"
        assert await ble.stop_scan(aid) is True
        assert aid not in ble.scan_uncertain

        # Case C: External / Classic discovery active while BLE owns no scan -> 0 StopDiscovery.
        stop_before = len(stop_calls)
        adapter_props["Discovering"] = Variant("b", True)
        assert await ble.stop_scan(aid) is True
        assert len(stop_calls) == stop_before

        # Same sender still owns a session despite Discovering=False.
        fail_stop_mode[0] = "none"
        fail_start_busy[0] = True
        with pytest.raises(Fault, match="outcome_unknown"):
            await ble.start_scan(aid, "active", obs.append)
        assert len(stop_calls) == stop_before + 1
        assert stop_calls[-1] == start_calls[-1]
        adapter_props["Discovering"] = Variant("b", True)  # Another sender.
        assert await ble.is_discovering(aid) is False
        fail_start_busy[0] = False
        await ble.start_scan(aid, "active", obs.append)
        assert aid in ble.scanning
        assert await ble.stop_scan(aid)

        fail_start_busy[0] = True
        fail_stop_mode[0] = "noreply"
        with pytest.raises(Fault, match="outcome_unknown"):
            await ble.start_scan(aid, "active", obs.append)
        assert await ble.is_discovering(aid) is None
        before = len(start_calls)
        with pytest.raises(Fault, match="outcome_unknown"):
            await ble.start_scan(aid, "active", obs.append)
        assert len(start_calls) == before
    finally:
        await ble.close()
        if server:
            server.disconnect()
        daemon.terminate()
        await daemon.wait()


async def test_r20_bluez_restart_and_dbus_reconnect_recover_scan_and_connections(
    tmp_path, monkeypatch
):
    from bluadio.ble import BleProxy
    from bluadio.runtime import Database

    daemon = await asyncio.create_subprocess_exec(
        "dbus-daemon",
        "--session",
        "--nofork",
        "--print-address=1",
        stdout=asyncio.subprocess.PIPE,
    )
    server = None
    db = Database(tmp_path / "r20.sqlite")
    ble = BleBlueZ()
    proxy = BleProxy("bridge-r20", db, ble, lambda: 100.0)
    try:
        address = (await asyncio.wait_for(daemon.stdout.readline(), 2)).decode().strip()
        monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", address)

        adapter_mac = "AA:BB:CC:DD:EE:20"
        adapter_path = "/org/bluez/hci0"
        aid = _adapter_id(adapter_mac)
        dev_addr = "11:22:33:44:55:20"
        dev_path = adapter_path + "/dev_11_22_33_44_55_20"

        def make_server_state():
            adapter_props = {
                "Address": Variant("s", adapter_mac),
                "Name": Variant("s", "hci0"),
                "Powered": Variant("b", True),
                "Discovering": Variant("b", False),
                "Roles": Variant("as", ["central"]),
            }
            dev_props = {
                "Adapter": Variant("o", adapter_path),
                "Address": Variant("s", dev_addr),
                "AddressType": Variant("s", "public"),
                "RSSI": Variant("n", -60),
                "Paired": Variant("b", False),
                "Connected": Variant("b", False),
                "ServicesResolved": Variant("b", False),
            }
            objects = {
                adapter_path: {ADAPTER: adapter_props},
                dev_path: {DEVICE: dev_props},
            }
            calls = {"start": 0, "stop": 0}

            def handle(msg):
                if msg.message_type != MessageType.METHOD_CALL:
                    return None
                if msg.member == "GetManagedObjects":
                    return Message.new_method_return(msg, "a{oa{sa{sv}}}", [objects])
                if msg.member == "SetDiscoveryFilter":
                    return Message.new_method_return(msg)
                if msg.member == "StartDiscovery":
                    calls["start"] += 1
                    adapter_props["Discovering"] = Variant("b", True)
                    return Message.new_method_return(msg)
                if msg.member == "StopDiscovery":
                    calls["stop"] += 1
                    adapter_props["Discovering"] = Variant("b", False)
                    return Message.new_method_return(msg)
                if msg.member == "Connect":
                    dev_props["Connected"] = Variant("b", True)
                    dev_props["ServicesResolved"] = Variant("b", True)
                    return Message.new_method_return(msg)
                if msg.member == "Disconnect":
                    dev_props["Connected"] = Variant("b", False)
                    return Message.new_method_return(msg)
                return Message.new_method_return(msg)

            return adapter_props, dev_props, calls, handle

        # Start BlueZ server #1
        server = await MessageBus(bus_address=address).connect()
        await server.request_name(BLUEZ)
        owner1 = server.unique_name
        _ap1, _dp1, calls1, handle1 = make_server_state()
        server.add_message_handler(handle1)

        cfg_on = {
            "enabled": True,
            "adapters": {
                aid: {
                    "role": "dual",
                    "scan_mode": "active",
                    "connect_enabled": True,
                    "max_slots": 1,
                    "approved_devices": [
                        {"address": dev_addr, "address_type": "public"}
                    ],
                }
            },
        }
        await proxy.apply_config(cfg_on)
        assert calls1["start"] == 1
        assert aid in ble.scanning
        assert aid in proxy.scanning
        assert proxy.state()["adapters"][0]["scan_mode"] == "active"

        await proxy.connect(
            {
                "request_id": "00000000-0000-4000-8000-000000000021",
                "adapter_id": aid,
                "address": dev_addr,
                "address_type": "public",
            }
        )
        assert len(proxy.connections) == 1
        assert proxy.state()["adapters"][0]["slots_free"] == 0

        # Scenario A: BlueZ restart (owner1 -> owner2)
        sess_before = ble.scan_session()
        server.disconnect()
        server = await MessageBus(bus_address=address).connect()
        await server.request_name(BLUEZ)
        owner2 = server.unique_name
        assert owner2 != owner1
        ap2, dp2, calls2, handle2 = make_server_state()
        server.add_message_handler(handle2)

        await proxy.refresh_adapters()
        assert ble.scan_session() > sess_before
        assert not proxy.connections
        assert proxy.state()["adapters"][0]["slots_free"] == 1
        assert calls2["start"] == 1
        assert aid in ble.scanning
        assert aid in proxy.scanning
        assert aid in ble.observers
        assert proxy.state()["adapters"][0]["scan_mode"] == "active"

        # Repeated refreshes must NOT duplicate StartDiscovery.
        for _ in range(3):
            await proxy.refresh_adapters()
        assert calls2["start"] == 1

        # Advertisement resumes on server #2.
        proxy.last_ad_at.pop(aid, None)
        server.send(
            Message.new_signal(
                dev_path,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [DEVICE, {"RSSI": Variant("n", -55)}, []],
            )
        )
        await asyncio.sleep(0.05)
        assert aid in proxy.last_ad_at

        # New GATT connection succeeds on freed slot.
        await proxy.connect(
            {
                "request_id": "00000000-0000-4000-8000-000000000022",
                "adapter_id": aid,
                "address": dev_addr,
                "address_type": "public",
            }
        )
        assert len(proxy.connections) == 1
        assert proxy.state()["adapters"][0]["slots_free"] == 0

        # Scenario B: D-Bus reconnect (same BlueZ owner2, Connected=True survives)
        sess_before_rec = ble.scan_session()
        ble.bus.disconnect()
        ap2["Discovering"] = Variant("b", False)
        await proxy.refresh_adapters()
        assert ble.scan_session() > sess_before_rec
        assert calls2["start"] == 2
        assert aid in ble.scanning
        assert aid in proxy.scanning
        assert aid in ble.observers
        assert len(proxy.connections) == 1
        assert proxy.state()["adapters"][0]["slots_free"] == 0

        for _ in range(3):
            await proxy.refresh_adapters()
        assert calls2["start"] == 2

        proxy.last_ad_at.pop(aid, None)
        server.send(
            Message.new_signal(
                dev_path,
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                "sa{sv}as",
                [DEVICE, {"RSSI": Variant("n", -52)}, []],
            )
        )
        await asyncio.sleep(0.05)
        assert aid in proxy.last_ad_at

        # D-Bus reconnect where GATT device disconnected while bus was down.
        ble.bus.disconnect()
        ap2["Discovering"] = Variant("b", False)
        dp2["Connected"] = Variant("b", False)
        await proxy.refresh_adapters()
        assert not proxy.connections
        assert proxy.state()["adapters"][0]["slots_free"] == 1
        assert calls2["start"] == 3

        # Scenario C: OFF state must NOT start scan after BlueZ restart.
        await proxy.apply_config({"enabled": False, "adapters": {}})
        server.disconnect()
        server = await MessageBus(bus_address=address).connect()
        await server.request_name(BLUEZ)
        _ap3, _dp3, calls3, handle3 = make_server_state()
        server.add_message_handler(handle3)

        for _ in range(3):
            await proxy.refresh_adapters()
        await proxy._reconcile_scans()
        assert calls3["start"] == 0
        assert proxy.scanning == set()
    finally:
        await proxy.stop()
        db.db.close()
        if server:
            server.disconnect()
        daemon.terminate()
        await daemon.wait()


def test_item3_extract_ad_and_device_update_provenance():
    from bluadio.ble_bluez import _extract_ad

    # Classic-only audio device with public AddressType MUST be rejected.
    classic_only = {
        "Address": "AA:BB:CC:DD:EE:01",
        "AddressType": "public",
        "Class": 0x240414,
        "UUIDs": [SINK, "0000110e-0000-1000-8000-00805f9b34fb"],
        "Name": "Living Room Speaker",
        "RSSI": -55,
    }
    assert _extract_ad(classic_only, 10.0) is None

    # Bare public AddressType with no ad fields MUST be rejected.
    assert (
        _extract_ad({"Address": "AA:BB:CC:DD:EE:02", "AddressType": "public"}, 10.0)
        is None
    )

    # LE-only name advertisement (no Classic markers) MUST be preserved.
    le_name_only = {
        "Address": "11:22:33:44:55:01",
        "AddressType": "public",
        "Name": "BLE Sensor",
        "RSSI": -62,
    }
    ad_le = _extract_ad(le_name_only, 10.0)
    assert ad_le is not None
    assert ad_le["name"] == "BLE Sensor"

    # Dual-mode device WITH genuine LE ManufacturerData MUST be preserved.
    dual_with_le = {
        **classic_only,
        "ManufacturerData": {76: b"\x02\x15\x00"},
    }
    ad_dual = _extract_ad(dual_with_le, 10.0)
    assert ad_dual is not None
    assert ad_dual["manufacturer_data"] == {"76": "021500"}

    # _on_device_update must NOT re-emit cached BLE ads on Alias/classic UUID/Name changes
    # for dual-mode devices, while still emitting genuine LE payload updates.
    ble = BleBlueZ(clock=lambda: 10.0)
    ble.adapters_by_path["/org/bluez/hci0"] = "bt-0"
    emitted = []
    ble.observers["bt-0"] = emitted.append

    path_dual = "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_01"
    ble._on_device_update(
        path_dual,
        {"Adapter": "/org/bluez/hci0", **dual_with_le},
        is_new=True,
    )
    assert len(emitted) == 1
    # Classic name/alias/UUID/RSSI updates on dual-mode device emit 0 new BLE ads.
    ble._on_device_update(path_dual, {"Name": "Renamed Speaker"}, is_new=False)
    ble._on_device_update(path_dual, {"Alias": "Alias Speaker"}, is_new=False)
    ble._on_device_update(
        path_dual,
        {"UUIDs": [SINK, "0000110c-0000-1000-8000-00805f9b34fb"]},
        is_new=False,
    )
    ble._on_device_update(path_dual, {"RSSI": -50}, is_new=False)
    assert len(emitted) == 1
    # Genuine LE ManufacturerData update emits.
    ble._on_device_update(
        path_dual, {"ManufacturerData": {76: b"\x02\x15\x01"}}, is_new=False
    )
    assert len(emitted) == 2

    # LE-only device: unchanged Name/UUIDs/Alias emit 0; RSSI emits.
    path_le = "/org/bluez/hci0/dev_11_22_33_44_55_01"
    ble._on_device_update(
        path_le,
        {
            "Adapter": "/org/bluez/hci0",
            **le_name_only,
            "UUIDs": ["0000180f-0000-1000-8000-00805f9b34fb"],
        },
        is_new=True,
    )
    assert len(emitted) == 3
    ble._on_device_update(path_le, {"Name": "BLE Sensor"}, is_new=False)
    ble._on_device_update(path_le, {"Alias": "Something"}, is_new=False)
    ble._on_device_update(
        path_le, {"UUIDs": ["0000180f-0000-1000-8000-00805f9b34fb"]}, is_new=False
    )
    assert len(emitted) == 3
    ble._on_device_update(path_le, {"RSSI": -60}, is_new=False)
    assert len(emitted) == 4


async def test_item2_bluez_connect_fails_when_services_unresolved_and_single_deadline():
    now = [0.0]

    def clock():
        return now[0]

    ble = BleBlueZ(clock=clock)
    dev_path = "/org/bluez/hci0/dev_11_22_33_44_55_66"
    dev_props = {
        "Adapter": "/org/bluez/hci0",
        "Address": "11:22:33:44:55:66",
        "AddressType": "public",
        "Connected": False,
        "Paired": False,
        "ServicesResolved": False,
    }
    limits = []

    async def fake_find(aid, addr, *, limit=None):
        limits.append(("find", limit))
        return dev_path, dict(dev_props)

    async def fake_call(path, iface, member, *args, limit=10.0, **kwargs):
        limits.append((member, limit))
        if member == "Connect":
            dev_props["Connected"] = True
            now[0] += 0.6  # Consumes part of the single 1.0s budget.
        return []

    async def fake_sleep(delay):
        now[0] += max(delay, 0.25)

    ble._find_device = fake_find
    ble.call = fake_call
    import bluadio.ble_bluez as bb

    orig_sleep = bb.asyncio.sleep
    bb.asyncio.sleep = fake_sleep
    try:
        with pytest.raises(TimeoutError):
            await ble.connect(
                "bt-0",
                "11:22:33:44:55:66",
                "public",
                1.0,
                False,
                lambda: None,
                lambda: None,
            )
        # Every D-Bus call was bounded by the single 1.0s deadline.
        connect_limit = next(lim for m, lim in limits if m == "Connect")
        assert connect_limit <= 1.0
        post_find_limits = [lim for m, lim in limits if m == "find"][1:]
        assert post_find_limits and all(lim <= 0.41 for lim in post_find_limits)
    finally:
        bb.asyncio.sleep = orig_sleep


async def test_p1_02_and_p1_03_and_p2_bluez_tri_state_pending_and_notify_cleanup():
    now = [10.0]
    ble = BleBlueZ(clock=lambda: now[0], connect_settle_s=35.0)
    aid = "bt-0"
    addr = "11:22:33:44:55:66"
    dev_path = "/org/bluez/hci0/dev_11_22_33_44_55_66"
    ble.paths[aid] = "/org/bluez/hci0"
    ble.adapters_by_path["/org/bluez/hci0"] = aid
    dev_props = {
        "Adapter": "/org/bluez/hci0",
        "Address": addr,
        "AddressType": "public",
        "Connected": False,
        "Paired": True,
        "ServicesResolved": True,
    }
    calls = []

    async def lookup_fault(a, ad, *, limit=None):
        raise Fault("gatt_failed", 409)

    # P1-02: lookup fault returns None (unknown), never False.
    ble._lookup_device = lookup_fault
    assert await ble.is_paired(aid, addr) is None

    async def lookup_ok(a, ad, *, limit=None):
        return dev_path, dict(dev_props)

    async def fake_call(path, iface, member, *args, limit=10.0, **kwargs):
        calls.append(member)
        if member == "Connect":
            raise TimeoutError
        return []

    ble._lookup_device = lookup_ok
    ble.call = fake_call

    # P1-03: Connect timeout marks pending_connects; immediate Connected=False keeps ownership.
    with pytest.raises(TimeoutError):
        await ble.connect(aid, addr, "public", 1.0, True, lambda: None, lambda: None)
    assert "Pair" not in calls
    assert (aid, addr) in ble.pending_connects
    assert (aid, addr) in ble.owned_connections
    assert await ble.disconnect(aid, addr) is False
    assert (aid, addr) in ble.owned_connections
    assert await ble.is_connected(aid, addr) is None

    # Late Connected=True moves from pending to late_connected while keeping ownership.
    ble.devices[dev_path] = dict(dev_props)
    ble._on_device_update(dev_path, {"Connected": True}, is_new=False)
    assert (aid, addr) not in ble.pending_connects
    assert (aid, addr) in ble.late_connected
    assert (aid, addr) in ble.owned_connections

    # P2: unexpected disconnect clears notify tracking maps too.
    char_path = dev_path + "/service0010/char0012"
    ble.notify_paths[(aid, addr, 18)] = char_path
    ble.notify_cbs[(char_path, 18)] = lambda u, v: None
    ble.notify_cbs_by_path[char_path] = (18, lambda u, v: None)
    ble._notify_disconnect(dict(dev_props))
    assert not ble.notify_paths
    assert not ble.notify_cbs
    assert not ble.notify_cbs_by_path
    assert (aid, addr) not in ble.owned_connections

    # P1-02: unpair refuses dual-mode device before RemoveDevice.
    dev_props["Class"] = 0x240414
    dev_props["Paired"] = True
    calls.clear()
    with pytest.raises(Fault) as err:
        await ble.unpair(aid, addr)
    assert err.value.code == "dual_mode_unsupported"
    assert "RemoveDevice" not in calls


async def test_r21_approval_revoked_during_inflight_connect_keeps_quarantine(tmp_path):
    now = [10.0]
    aid = "bt-0"
    addr = "11:22:33:44:55:66"
    dev_path = "/org/bluez/hci0/dev_11_22_33_44_55_66"
    ble = BleBlueZ(clock=lambda: now[0], connect_settle_s=35.0)
    ble.paths[aid] = "/org/bluez/hci0"
    ble.adapters_by_path["/org/bluez/hci0"] = aid
    dev_props = {
        "Adapter": "/org/bluez/hci0",
        "Address": addr,
        "AddressType": "public",
        "Connected": False,
        "Paired": False,
        "ServicesResolved": False,
    }
    connect_started = asyncio.Event()
    release_connect = asyncio.Event()

    async def fake_adapters():
        return [
            {
                "adapter_id": aid,
                "name": "hci0",
                "transport": "usb",
                "available": True,
                "le_supported": True,
                "supported_scan_modes": ["active"],
                "error_code": None,
            }
        ]

    async def fake_lookup(a, ad, *, limit=None):
        return dev_path, dict(dev_props)

    async def fake_call(path, iface, member, *args, limit=10.0, **kwargs):
        if member == "Connect":
            connect_started.set()
            await release_connect.wait()
            dev_props["Connected"] = True
            dev_props["ServicesResolved"] = True
            return []
        return []

    async def fake_objects(*, limit=None):
        return {dev_path: {DEVICE: dict(dev_props)}}

    async def fake_start_scan(a, mode, cb):
        ble.scanning.add(a)

    async def fake_stop_scan(a):
        ble.scanning.discard(a)

    ble.adapters = fake_adapters
    ble.objects = fake_objects
    ble._lookup_device = fake_lookup
    ble.call = fake_call
    ble.start_scan = fake_start_scan
    ble.stop_scan = fake_stop_scan

    db = Database(tmp_path / "r21.sqlite")
    proxy = BleProxy("bridge-r21", db, ble, lambda: now[0])
    try:
        await proxy.refresh_adapters()
        await proxy.apply_config(
            {
                "enabled": True,
                "adapters": {
                    aid: {
                        "role": "dual",
                        "scan_mode": "active",
                        "connect_enabled": True,
                        "max_slots": 1,
                        "approved_devices": [
                            {"address": addr, "address_type": "public"}
                        ],
                    }
                },
            }
        )
        conn_task = asyncio.create_task(
            proxy.connect(
                {
                    "request_id": "00000000-0000-4000-8000-000000000021",
                    "adapter_id": aid,
                    "address": addr,
                    "address_type": "public",
                }
            )
        )
        await connect_started.wait()
        # Revoke approval while BlueZ Connect is still pending and Connected=False.
        await proxy.apply_config(
            {
                "enabled": True,
                "adapters": {
                    aid: {
                        "role": "dual",
                        "scan_mode": "active",
                        "connect_enabled": True,
                        "max_slots": 1,
                        "approved_devices": [],
                    }
                },
            }
        )
        assert dev_props["Connected"] is False
        assert proxy.quarantined
        assert proxy.slots
        assert (aid, addr) in ble.owned_connections
        assert (aid, addr) in ble.pending_connects

        # Now let BlueZ Connect complete late with Connected=True.
        release_connect.set()
        with pytest.raises(Fault) as err:
            await conn_task
        assert err.value.code == "stale_handle"

        # Refresh adapters: late connection MUST remain tracked & quarantined.
        await proxy.refresh_adapters()
        assert dev_props["Connected"] is True
        assert proxy.quarantined
        assert proxy.slots
        assert (aid, addr) in ble.owned_connections
    finally:
        await proxy.stop()
        db.db.close()


async def test_r22_approval_revoked_during_unpair_lookup_blocks_remove_device(tmp_path):
    now = [10.0]
    aid = "bt-0"
    addr = "11:22:33:44:55:66"
    dev_path = "/org/bluez/hci0/dev_11_22_33_44_55_66"
    ble = BleBlueZ(clock=lambda: now[0])
    ble.paths[aid] = "/org/bluez/hci0"
    ble.adapters_by_path["/org/bluez/hci0"] = aid
    dev_props = {
        "Adapter": "/org/bluez/hci0",
        "Address": addr,
        "AddressType": "public",
        "Connected": False,
        "Paired": False,
        "ServicesResolved": True,
    }
    calls: list[str] = []
    pause_unpair_lookup = False
    unpair_lookup_entered = asyncio.Event()
    release_unpair_lookup = asyncio.Event()

    async def fake_adapters():
        return [
            {
                "adapter_id": aid,
                "name": "hci0",
                "transport": "usb",
                "available": True,
                "le_supported": True,
                "supported_scan_modes": ["active"],
                "error_code": None,
            }
        ]

    async def fake_lookup(a, ad, *, limit=None):
        if pause_unpair_lookup:
            unpair_lookup_entered.set()
            await release_unpair_lookup.wait()
        return dev_path, dict(dev_props)

    async def fake_call(path, iface, member, *args, limit=10.0, **kwargs):
        calls.append(member)
        if member == "Connect":
            dev_props["Connected"] = True
        elif member == "Disconnect":
            dev_props["Connected"] = False
        elif member == "RemoveDevice":
            dev_props["Paired"] = False
        return []

    async def fake_objects(*, limit=None):
        return {dev_path: {DEVICE: dict(dev_props)}}

    async def fake_start_scan(a, mode, cb):
        ble.scanning.add(a)

    async def fake_stop_scan(a):
        ble.scanning.discard(a)

    ble.adapters = fake_adapters
    ble.objects = fake_objects
    ble._lookup_device = fake_lookup
    ble.call = fake_call
    ble.start_scan = fake_start_scan
    ble.stop_scan = fake_stop_scan

    db = Database(tmp_path / "r22.sqlite")
    proxy = BleProxy("bridge-r22", db, ble, lambda: now[0])
    try:
        await proxy.refresh_adapters()
        await proxy.apply_config(
            {
                "enabled": True,
                "adapters": {
                    aid: {
                        "role": "dual",
                        "scan_mode": "active",
                        "connect_enabled": True,
                        "max_slots": 1,
                        "approved_devices": [
                            {"address": addr, "address_type": "public"}
                        ],
                    }
                },
            }
        )
        conn = await proxy.connect(
            {
                "request_id": "00000000-0000-4000-8000-000000000031",
                "adapter_id": aid,
                "address": addr,
                "address_type": "public",
            }
        )
        handle, gen = conn["connection_handle"], conn["session_generation"]
        # Mark bond as service-owned and Paired=True.
        dev_props["Paired"] = True
        db.add_ble_bond(aid, addr)

        # Pause inside BleBlueZ.unpair()'s _find_device await, then revoke approval.
        orig_find = ble._find_device

        async def paused_find(a, ad, *, limit=None):
            if pause_unpair_lookup:
                unpair_lookup_entered.set()
                await release_unpair_lookup.wait()
            return await orig_find(a, ad, limit=limit)

        ble._find_device = paused_find
        pause_unpair_lookup = True
        unpair_task = asyncio.create_task(
            proxy.pair(
                handle,
                {
                    "request_id": "00000000-0000-4000-8000-000000000032",
                    "generation": gen,
                    "action": "unpair",
                },
            )
        )
        await unpair_lookup_entered.wait()
        # Revoke approval before unpair finishes its lookup.
        pause_unpair_lookup = False
        await proxy.apply_config(
            {
                "enabled": True,
                "adapters": {
                    aid: {
                        "role": "dual",
                        "scan_mode": "active",
                        "connect_enabled": True,
                        "max_slots": 1,
                        "approved_devices": [],
                    }
                },
            }
        )
        assert not proxy.connections
        release_unpair_lookup.set()
        with pytest.raises(Fault) as err:
            await unpair_task
        assert err.value.code == "stale_handle"
        assert "RemoveDevice" not in calls
        assert db.has_ble_bond(aid, addr) is True
        assert dev_props["Paired"] is True
    finally:
        await proxy.stop()
        db.db.close()


async def test_r28_explicit_gatt_failed_releases_slot_without_quarantine(tmp_path):
    now = [10.0]
    aid = "bt-0"
    addr = "11:22:33:44:55:66"
    dev_path = "/org/bluez/hci0/dev_11_22_33_44_55_66"
    ble = BleBlueZ(clock=lambda: now[0], connect_settle_s=35.0)
    ble.paths[aid] = "/org/bluez/hci0"
    ble.adapters_by_path["/org/bluez/hci0"] = aid
    dev_props = {
        "Adapter": "/org/bluez/hci0",
        "Address": addr,
        "AddressType": "public",
        "Connected": False,
        "Paired": False,
        "ServicesResolved": False,
    }
    fail_once = [True]

    async def fake_adapters():
        return [
            {
                "adapter_id": aid,
                "name": "hci0",
                "transport": "usb",
                "available": True,
                "le_supported": True,
                "supported_scan_modes": ["active"],
                "error_code": None,
            }
        ]

    async def fake_lookup(a, ad, *, limit=None):
        return dev_path, dict(dev_props)

    async def fake_objects(*, limit=None):
        return {dev_path: {DEVICE: dict(dev_props)}}

    async def fake_call(path, iface, member, *args, limit=10.0, **kwargs):
        if member == "Connect":
            if fail_once[0]:
                fail_once[0] = False
                raise Fault("gatt_failed", 409)
            dev_props["Connected"] = True
            dev_props["ServicesResolved"] = True
        elif member == "Disconnect":
            dev_props["Connected"] = False
        return []

    async def fake_start_scan(a, mode, cb):
        ble.scanning.add(a)

    async def fake_stop_scan(a):
        ble.scanning.discard(a)

    ble.adapters = fake_adapters
    ble._lookup_device = fake_lookup
    ble.objects = fake_objects
    ble.call = fake_call
    ble.start_scan = fake_start_scan
    ble.stop_scan = fake_stop_scan

    db = Database(tmp_path / "r28.sqlite")
    proxy = BleProxy("bridge-r28", db, ble, lambda: now[0])
    try:
        await proxy.refresh_adapters()
        await proxy.apply_config(
            {
                "enabled": True,
                "adapters": {
                    aid: {
                        "role": "dual",
                        "scan_mode": "active",
                        "connect_enabled": True,
                        "max_slots": 1,
                        "approved_devices": [
                            {"address": addr, "address_type": "public"}
                        ],
                    }
                },
            }
        )
        with pytest.raises(Fault) as err:
            await proxy.connect(
                {
                    "request_id": "00000000-0000-4000-8000-000000000041",
                    "adapter_id": aid,
                    "address": addr,
                    "address_type": "public",
                }
            )
        assert err.value.code == "gatt_failed"
        assert dev_props["Connected"] is False
        assert proxy.slots == {}
        assert proxy.quarantined == {}
        assert ble.pending_connects == {}
        assert ble.owned_connections == set()

        # Immediate retry succeeds without waiting for connect_settle_s.
        conn = await proxy.connect(
            {
                "request_id": "00000000-0000-4000-8000-000000000042",
                "adapter_id": aid,
                "address": addr,
                "address_type": "public",
            }
        )
        assert conn["services_resolved"] is True
    finally:
        await proxy.stop()
        db.db.close()


async def test_passive_monitor_registration_and_release():
    from unittest.mock import Mock

    from bluadio.ble_bluez import MONITOR_MANAGER

    ble = BleBlueZ()
    aid = "bt-demo"
    path = "/org/bluez/hci0"
    ble.paths[aid] = path
    ble.gatt_objects[path] = {
        MONITOR_MANAGER: {"SupportedMonitorTypes": ["or_patterns"]}
    }
    ble.bus = Mock(connected=True)
    ble.open = AsyncMock()
    ble.call = AsyncMock()
    await ble.start_scan(aid, "passive", lambda adv: None)
    obj, monitor = ble.monitors[aid]
    ble.call.assert_awaited_once_with(
        path, MONITOR_MANAGER, "RegisterMonitor", "o", [obj]
    )
    ble.bus.export.assert_called_once_with(obj, monitor)
    assert 0 < len(monitor.Patterns) <= 16
    assert await ble.stop_scan(aid)
    ble.call.assert_awaited_with(path, MONITOR_MANAGER, "UnregisterMonitor", "o", [obj])
    ble.bus.unexport.assert_called_once_with(obj, monitor)
    assert not ble.monitors
