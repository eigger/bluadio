import asyncio
from unittest.mock import AsyncMock

import pytest
from dbus_fast import Message, MessageType, Variant

from bluadio.bluez import ADAPTER, AGENT, DEVICE, SINK, BlueZ
from bluadio.ledger import Fault


def test_scoped_agent():
    radio = BlueZ()
    radio.owner = ":1.3"
    radio.allowed["/approved"] = lambda: True

    def request(path, member="RequestAuthorization", sender=":1.3"):
        msg = Message(
            path=AGENT,
            interface="org.bluez.Agent1",
            member=member,
            sender=sender,
            signature="o",
            body=[path],
            serial=1,
        )
        return radio.handle(msg)

    assert request("/approved").message_type == MessageType.METHOD_RETURN
    assert request("/other").message_type == MessageType.ERROR
    assert request("/approved", "RequestPinCode").message_type == MessageType.ERROR
    assert request("/approved", sender=":1.4") is None
    radio.allowed["/approved"] = lambda: False
    assert request("/approved").message_type == MessageType.ERROR


async def test_cached_bond_not_observation():
    radio = BlueZ()
    radio.open = AsyncMock()
    radio.objects = AsyncMock(
        return_value={
            "/a": {
                ADAPTER: {
                    "Address": Variant("s", "02:00:00:00:00:01"),
                    "Powered": Variant("b", True),
                }
            },
            "/d": {
                DEVICE: {
                    "Address": Variant("s", "02:00:00:00:00:02"),
                    "UUIDs": Variant("as", [SINK]),
                    "Adapter": Variant("o", "/a"),
                    "Paired": Variant("b", True),
                }
            },
        }
    )
    found = []
    radio.observers["/a"] = found.append
    first = await radio.adapters()
    assert not found
    radio.update("/d", {"RSSI": -55})
    assert found[0]["sink"]
    radio.objects.return_value["/b"] = radio.objects.return_value.pop("/a")
    assert (await radio.adapters())[0]["adapter_id"] == first[0]["adapter_id"]


async def test_failed_pair_does_not_cancel_another_agent():
    radio = BlueZ()
    radio.agent = True
    radio.device = AsyncMock(return_value=("/d", {}))
    radio.call = AsyncMock(side_effect=Fault("pairing_rejected"))
    with pytest.raises(Fault):
        await radio.pair("a", "address", lambda: True)
    radio.call.assert_awaited_once_with("/d", DEVICE, "Pair")
    assert not radio.allowed


async def test_cancel_waits_for_bluez():
    radio = BlueZ()
    radio.device = AsyncMock(return_value=("/d", {"Paired": True, "UUIDs": [SINK]}))
    started = asyncio.Event()
    reply = asyncio.Event()

    async def slow(*args):
        started.set()
        await reply.wait()

    radio.call = slow
    task = asyncio.create_task(radio.connect("a", "address", lambda: True))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    reply.set()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_private_dbus(monkeypatch):
    from dbus_fast.aio import MessageBus

    from bluadio.bluez import BLUEZ

    daemon = await asyncio.create_subprocess_exec(
        "dbus-daemon",
        "--session",
        "--nofork",
        "--print-address=1",
        stdout=asyncio.subprocess.PIPE,
    )
    radio = BlueZ()
    server = None
    scan = None
    try:
        address = (await asyncio.wait_for(daemon.stdout.readline(), 2)).decode().strip()
        assert address.startswith("unix:")
        monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", address)
        server = await MessageBus(bus_address=address).connect()
        await server.request_name(BLUEZ)
        a = "/org/bluez/hci7"
        path = a + "/dev_02_00_00_00_00_01"
        remote = "02:00:00:00:00:01"
        attrs = {
            "Adapter": Variant("o", a),
            "Address": Variant("s", remote),
            "UUIDs": Variant("as", [SINK]),
            "Paired": Variant("b", False),
            "Connected": Variant("b", False),
        }
        local = {
            "Address": Variant("s", "02:00:00:00:00:02"),
            "Powered": Variant("b", False),
        }
        objects = {
            a: {ADAPTER: local},
            path: {DEVICE: attrs},
        }
        calls = []

        def handle(msg):
            if msg.message_type != MessageType.METHOD_CALL:
                return None
            calls.append(msg.member)
            if msg.member == "GetManagedObjects":
                return Message.new_method_return(msg, "a{oa{sa{sv}}}", [objects])
            if msg.member == "Set":
                assert msg.signature == "ssv" and msg.body[:2] == [ADAPTER, "Powered"]
                if calls.count("Set") == 1:
                    return Message.new_error(msg, "org.bluez.Error.Busy", "")
                local["Powered"] = msg.body[2]
            if msg.member == "SetDiscoveryFilter":
                assert msg.body[0]["Transport"].value == "bredr"
            if msg.member == "StartDiscovery":
                server.send(
                    Message.new_signal(
                        path,
                        "org.freedesktop.DBus.Properties",
                        "PropertiesChanged",
                        "sa{sv}as",
                        [DEVICE, {"RSSI": Variant("n", -45)}, []],
                    )
                )
            if msg.member == "Pair":
                attrs["Paired"] = Variant("b", True)
            if msg.member in ("ConnectProfile", "DisconnectProfile"):
                assert msg.body == [SINK]
                attrs["Connected"] = Variant("b", msg.member == "ConnectProfile")
            return Message.new_method_return(msg)

        server.add_message_handler(handle)
        async with asyncio.timeout(5):
            adapter = (await radio.adapters())[0]["adapter_id"]
            await radio.power(adapter)
            assert (await radio.adapters())[0]["available"]
            found = asyncio.Queue()
            scan = asyncio.create_task(radio.scan(adapter, found.put_nowait))
            assert (await found.get())["address"] == remote
            scan.cancel()
            with pytest.raises(asyncio.CancelledError):
                await scan
            assert "Pair" not in calls and "ConnectProfile" not in calls
            assert await radio.pair(adapter, remote, lambda: True)
            assert not await radio.pair(adapter, remote, lambda: True)
            await radio.connect(adapter, remote, lambda: True)
            assert await radio.disconnect(adapter, remote)
            assert (
                calls.count("StartDiscovery")
                == calls.count("StopDiscovery")
                == calls.count("Pair")
                == 1
            )
    finally:
        if scan:
            scan.cancel()
            await asyncio.gather(scan, return_exceptions=True)
        await radio.close()
        if server:
            server.disconnect()
        daemon.terminate()
        await daemon.wait()


async def test_power_waits_until_the_adapter_is_on(monkeypatch):
    monkeypatch.setattr("bluadio.bluez.asyncio.sleep", AsyncMock())
    radio = BlueZ()
    radio.open = AsyncMock()
    adapter = {
        "Address": Variant("s", "02:00:00:00:00:01"),
        "Powered": Variant("b", False),
    }
    radio.objects = AsyncMock(return_value={"/a": {ADAPTER: adapter}})
    (entry,) = await radio.adapters()
    assert not entry["available"] and entry["error_code"] == "powered_off"
    calls = []

    async def call(path, interface, member, sig, body):
        calls.append((path, member, *body[:2], body[2].value))
        if len(calls) == 1:
            raise Fault("disconnected")  # org.bluez.Error.Busy
        adapter["Powered"] = Variant("b", True)

    radio.call = call
    await radio.power(entry["adapter_id"])
    assert calls == [("/a", "Set", ADAPTER, "Powered", True)] * 2
    await radio.power(entry["adapter_id"])
    assert len(calls) == 2
    assert (await radio.adapters())[0]["error_code"] is None
    adapter["Address"] = Variant("s", "02:00:00:00:00:09")
    adapter["Powered"] = Variant("b", False)
    with pytest.raises(Fault, match="adapter_unavailable"):
        await radio.power(entry["adapter_id"])
    assert len(calls) == 2
