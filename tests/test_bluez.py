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
