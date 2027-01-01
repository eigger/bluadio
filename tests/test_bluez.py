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
    radio.call.assert_awaited_once_with("/d", DEVICE, "Pair", limit=40)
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
            if msg.member == "StartDiscovery" and path not in objects:
                objects[path] = {DEVICE: attrs}
                found = {DEVICE: attrs | {"RSSI": Variant("n", -45)}}
                server.send(
                    Message.new_signal(
                        "/",
                        "org.freedesktop.DBus.ObjectManager",
                        "InterfacesAdded",
                        "oa{sa{sv}}",
                        [path, found],
                    )
                )
            elif msg.member == "StartDiscovery":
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
            del objects[path]  # BlueZ forgets an unpaired device after a while.
            assert await radio.pair(adapter, remote, lambda: True)
            assert not await radio.pair(adapter, remote, lambda: True)
            await radio.connect(adapter, remote, lambda: True)
            assert await radio.disconnect(adapter, remote)
            assert calls.count("StartDiscovery") == calls.count("StopDiscovery") == 2
            assert calls.count("Pair") == 1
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


def found(address):
    return {"address": address, "sink": False, "audio": True}


async def test_pairing_searches_again_only_for_the_approved_speaker(monkeypatch):
    monkeypatch.setattr("bluadio.bluez.SEARCH", 0.05)
    radio = BlueZ()
    radio.agent = True
    radio.device = AsyncMock(side_effect=Fault("bond_missing"))
    radio.call = AsyncMock()
    stopped = []

    async def scan(adapter, observe):
        observe(found("02:00:00:00:00:09"))
        try:
            await asyncio.Event().wait()
        finally:
            stopped.append(adapter)

    radio.scan = scan
    with pytest.raises(Fault, match="bond_missing"):
        await radio.pair("a", "02:00:00:00:00:AB", lambda: True)
    assert stopped == ["a"] and radio.device.await_count == 2
    radio.call.assert_not_awaited()

    task = asyncio.create_task(radio.pair("a", "02:00:00:00:00:AB", lambda: True))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped == ["a", "a"]


async def test_lease_lost_during_the_search_prevents_pairing():
    radio = BlueZ()
    radio.agent = True
    radio.device = AsyncMock(side_effect=[Fault("bond_missing"), ("/d", {})])
    radio.call = AsyncMock()

    async def scan(adapter, observe):
        observe(found("02:00:00:00:00:ab"))
        await asyncio.Event().wait()

    radio.scan = scan
    with pytest.raises(Fault, match="lease_expired"):
        await radio.pair("a", "02:00:00:00:00:AB", lambda: False)
    radio.call.assert_not_awaited()


@pytest.mark.parametrize("late", [True, False])
async def test_services_named_after_pairing(monkeypatch, late):
    monkeypatch.setattr("bluadio.bluez.asyncio.sleep", AsyncMock())
    radio = BlueZ()
    radio.agent = True
    paired = {"Paired": True, "UUIDs": [], "ServicesResolved": False}
    done = paired | {"ServicesResolved": True, "UUIDs": [SINK] if late else ["other"]}
    states = [{}, paired, paired, done]
    radio.device = AsyncMock(side_effect=[("/d", s) for s in states])
    radio.call = AsyncMock()
    radio.remove = AsyncMock()
    if late:
        assert await radio.pair("a", "address", lambda: True)
        radio.remove.assert_not_awaited()
    else:
        with pytest.raises(Fault, match="unsupported_profile"):
            await radio.pair("a", "address", lambda: True)
        radio.remove.assert_awaited_once()


class Slow(BlueZ):
    """Pair never ends by itself. The settings choose what ends it."""

    def __init__(self, cancel=False, remove=False, wins=False):
        super().__init__()
        self.agent = True
        self.does = {"CancelPairing": cancel, "RemoveDevice": remove}
        self.wins = wins
        self.present = True
        self.paths = {"a": "/a"}
        self.calls = []
        self.reply = asyncio.Event()

    async def device(self, adapter, address):
        if not self.present:
            raise Fault("bond_missing")
        paired = self.reply.is_set() and self.wins
        return "/d", {"Paired": paired, "UUIDs": [SINK] if paired else []}

    async def call(self, path, interface, member, *args, limit=None):
        self.calls.append(member)
        if member == "Pair":
            await self.reply.wait()
            if not self.wins:
                raise Fault("pairing_rejected")
        elif not self.does[member]:
            raise Fault("disconnected")
        elif member == "CancelPairing":
            self.reply.set()
        else:
            self.present = False


@pytest.mark.parametrize(
    "radio, error, calls",
    [
        ({"cancel": True}, Fault, ["Pair", "CancelPairing"]),
        ({"remove": True}, Fault, ["Pair", "CancelPairing", "RemoveDevice"]),
        ({}, TimeoutError, ["Pair", "CancelPairing", "RemoveDevice"]),
        ({"cancel": True, "wins": True}, None, ["Pair", "CancelPairing"]),
    ],
)
async def test_slow_pairing_ends_with_a_known_result(monkeypatch, radio, error, calls):
    monkeypatch.setattr("bluadio.bluez.LIMIT", 0.05)
    real = asyncio.wait
    monkeypatch.setattr(
        "bluadio.bluez.asyncio.wait",
        lambda tasks, timeout, **k: real(tasks, timeout=min(timeout, 0.05), **k),
    )
    radio = Slow(**radio)
    if error:
        with pytest.raises(error) as caught:
            await radio.pair("a", "address", lambda: True)
        assert error is TimeoutError or caught.value.code == "timeout"
    else:
        assert await radio.pair("a", "address", lambda: True)
    assert radio.calls == calls and radio.allowed == {}


async def test_failed_search_is_not_reported_as_a_missing_speaker():
    radio = BlueZ()
    radio.device = AsyncMock(side_effect=Fault("bond_missing"))
    radio.scan = AsyncMock(side_effect=Fault("disconnected"))
    with pytest.raises(Fault, match="adapter_unavailable"):
        await radio.pair("a", "address", lambda: True)


async def test_bonded_filters_random_and_missing_addresses():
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
            "/good": {
                DEVICE: {
                    "Address": Variant("s", "02:00:00:00:00:02"),
                    "AddressType": Variant("s", "public"),
                    "Name": Variant("s", "Living Room"),
                    "UUIDs": Variant("as", [SINK]),
                    "Adapter": Variant("o", "/a"),
                    "Paired": Variant("b", True),
                    "Connected": Variant("b", True),
                }
            },
            "/random": {
                DEVICE: {
                    "Address": Variant("s", "C2:00:00:00:00:03"),
                    "AddressType": Variant("s", "random"),
                    "Name": Variant("s", "BLE"),
                    "UUIDs": Variant("as", [SINK]),
                    "Adapter": Variant("o", "/a"),
                    "Paired": Variant("b", True),
                }
            },
            "/no_addr": {
                DEVICE: {
                    "UUIDs": Variant("as", [SINK]),
                    "Adapter": Variant("o", "/a"),
                    "Paired": Variant("b", True),
                }
            },
        }
    )
    bonded = await radio.bonded()
    assert len(bonded) == 1
    assert bonded[0][1:] == ("02:00:00:00:00:02", "Living Room", True)

    # The signal cache answers without asking BlueZ again.
    adapter = bonded[0][0]
    assert radio.linked(adapter, "02:00:00:00:00:02") is True
    assert radio.linked("bt-unplugged", "02:00:00:00:00:02") is False
    radio.update("/good", {"Connected": False})
    assert radio.linked(adapter, "02:00:00:00:00:02") is False
    assert BlueZ().linked(adapter, "02:00:00:00:00:02") is None
    # The only adapter was unplugged. That is an answer, not a missing one.
    radio.update("/good", {"Connected": True})
    radio.objects = AsyncMock(return_value={})
    assert await radio.adapters() == []
    assert radio.linked(adapter, "02:00:00:00:00:02") is False


async def test_disconnect_falls_back_to_device_disconnect():
    radio = BlueZ()
    calls = []
    connected = True

    async def device(adapter, address):
        return "/d", {"Connected": connected}

    async def call(path, interface, member, sig="", body=None):
        nonlocal connected
        calls.append((member, body))
        if member == "Disconnect":
            connected = False

    radio.device = device
    radio.call = call
    assert await radio.disconnect("a", "addr") is True
    assert calls == [("DisconnectProfile", [SINK]), ("Disconnect", None)]


async def test_disconnect_falls_back_when_profile_disconnect_fails():
    radio = BlueZ()
    calls = []
    connected = True

    async def device(adapter, address):
        return "/d", {"Connected": connected}

    async def call(path, interface, member, sig="", body=None):
        nonlocal connected
        calls.append(member)
        if member == "DisconnectProfile":
            raise Fault("disconnected")
        connected = False

    radio.device = device
    radio.call = call
    assert await radio.disconnect("a", "addr") is True
    assert calls == ["DisconnectProfile", "Disconnect"]


async def test_disconnect_single_profile_skips_device_disconnect():
    radio = BlueZ()
    calls = []
    connected = True

    async def device(adapter, address):
        return "/d", {"Connected": connected}

    async def call(path, interface, member, sig="", body=None):
        nonlocal connected
        calls.append(member)
        if member == "DisconnectProfile":
            connected = False

    radio.device = device
    radio.call = call
    assert await radio.disconnect("a", "addr") is True
    assert calls == ["DisconnectProfile"]


async def test_disconnect_error_and_timeout_handling():
    radio = BlueZ()

    async def device(adapter, address):
        return "/d", {"Connected": True}

    async def fail_device(path, interface, member, sig="", body=None):
        if member == "Disconnect":
            raise Fault("disconnected")

    radio.device = device
    radio.call = fail_device
    assert await radio.disconnect("a", "addr") is False

    calls = []

    async def hang(path, interface, member, sig="", body=None):
        calls.append(member)
        raise TimeoutError

    radio.call = hang
    with pytest.raises(TimeoutError):
        await radio.disconnect("a", "addr")
    assert calls == ["DisconnectProfile"]


@pytest.mark.parametrize(
    "member, sender, expected",
    [
        ("ConnectProfile", ":1.3", None),
        ("ConnectProfile", ":1.9", TimeoutError),
        ("Pair", ":1.3", Fault),
    ],
)
async def test_already_connected_only_succeeds_for_owned_connect_profile(
    member, sender, expected
):
    radio = BlueZ()
    radio.owner = ":1.3"
    traced = []
    radio.trace = lambda kind, data: traced.append((kind, data))

    class FakeBus:
        connected = True

        async def call(self, msg):
            return Message(
                message_type=MessageType.ERROR,
                error_name="org.bluez.Error.AlreadyConnected",
                sender=sender,
                reply_serial=msg.serial or 1,
                signature="s",
                body=["Already Connected"],
            )

    radio.bus = FakeBus()
    if expected is None:
        assert await radio.call("/d", DEVICE, member, "s", [SINK]) == []
        assert traced == [
            ("bluetooth.call", {"method": member, "device": "/d", "error": None})
        ]
    else:
        with pytest.raises(expected):
            await radio.call("/d", DEVICE, member, "s", [SINK])
        assert traced[0][1]["error"] == "org.bluez.Error.AlreadyConnected"


async def test_delay_snapshot_signals_and_reconnect():
    from bluadio.bluez import MEDIA, SOURCE

    radio = BlueZ()
    radio.owner = ":1.3"
    radio.open = AsyncMock()
    device = "/org/bluez/hci0/dev_11_22_33_44_55_66"
    path = device + "/sep1/fd0"
    attrs = {"Device": Variant("o", device), "UUID": Variant("s", SOURCE)}
    radio.objects = AsyncMock(return_value={path: {MEDIA: attrs}})
    await radio.adapters()
    row = radio.delays[path]
    assert row["reporting"] == "unknown"
    events = []
    radio.trace = lambda k, data: events.append((k, data["current_ms"]))

    def signal(member, signature, body, sender=":1.3"):
        radio.handle(
            Message(
                message_type=MessageType.SIGNAL,
                path=path,
                interface="org.freedesktop.DBus.Properties",
                member=member,
                signature=signature,
                body=body,
                sender=sender,
            )
        )

    def change(delay, sender=":1.3"):
        signal(
            "PropertiesChanged",
            "sa{sv}as",
            [
                MEDIA,
                {"State": Variant("s", "active"), "Delay": Variant("q", delay)},
                [],
            ],
            sender,
        )

    change(999, ":1.4")
    change(0)
    change(0)
    change(1512)
    assert events == [("bluetooth.delay", 0), ("bluetooth.delay", 151.2)]
    assert row["device"] == "55:66" and row["reporting"] == "available"
    assert row["initial_ms"] == 0 and row["changes"][0]["state"] == "active"
    signal("PropertiesChanged", "sa{sv}as", [MEDIA, {}, ["Delay"]])
    assert row["current_ms"] is None
    for i in range(20):
        change(i)
    assert len(row["changes"]) == 16 and row["initial_ms"] == 0
    signal("InterfacesRemoved", "oas", [path, [MEDIA]])
    assert not radio.delays and radio.closed_delays[0]["state"] == "closed"
    signal(
        "InterfacesAdded",
        "oa{sa{sv}}",
        [path, {MEDIA: attrs | {"Delay": Variant("q", 1234)}}],
    )
    assert radio.delays[path]["initial_ms"] == 123.4
    assert not radio.delays[path]["changes"]
    radio.observe_delay(
        "/input", {"UUID": SINK, "Device": device, "Delay": 10}, snapshot=True
    )
    assert "/input" not in radio.delays
    radio.paths = {"bt-a": "/org/bluez/hci0", "bt-b": "/org/bluez/hci1"}
    address = "11:22:33:44:55:66"
    radio.devices[device] = {
        "Adapter": radio.paths["bt-a"],
        "Address": address,
        "Connected": True,
    }
    assert radio.output_delay("bt-a", address) == {
        "reporting": "available",
        "current_ms": 123.4,
    }
    assert radio.output_delay("bt-b", address) is None
    assert radio.output_delay("bt-a", "00:00:00:00:55:66") is None


def test_quiet_needs_every_stream_idle():
    from bluadio.bluez import SOURCE

    radio = BlueZ()
    address, device = "11:22:33:44:55:66", "/hci0/dev_11_22_33_44_55_66"
    radio.paths = {"bt-a": "/hci0"}
    radio.devices[device] = {"Address": address, "Adapter": "/hci0", "Connected": True}
    assert radio.quiet("bt-a", address)  # Connected, but without audio.
    values = {"UUID": SOURCE, "Device": device}
    radio.observe_delay("/t", values, snapshot=True)
    assert not radio.quiet("bt-a", address)  # The state is not known yet.
    for state, quiet in (("idle", True), ("pending", False), ("active", False)):
        radio.observe_delay("/t", {"State": state})
        assert radio.quiet("bt-a", address) is quiet


async def test_scan_include_all_uses_auto_transport_and_upgrades_live():
    radio = BlueZ()
    radio.paths = {"bt-a": "/a"}
    calls = []

    async def call(path, interface, member, sig="", body=None):
        calls.append((path, member, body))
        return []

    radio.call = call
    task = asyncio.create_task(radio.scan("bt-a", lambda obs: None, include_all=True))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    filt = calls[0][2][0]
    assert calls[0][:2] == ("/a", "SetDiscoveryFilter")
    assert filt["Transport"].value == "auto"
    assert filt["DuplicateData"].value is True

    calls.clear()
    task = asyncio.create_task(radio.scan("bt-a", lambda obs: None, include_all=False))
    await asyncio.sleep(0)
    assert calls[0][2][0]["Transport"].value == "bredr"
    radio.set_scan_include_all("bt-a", True)
    await asyncio.sleep(0)
    upgraded = [body[0] for _, member, body in calls if member == "SetDiscoveryFilter"]
    assert upgraded[-1]["Transport"].value == "auto"
    assert upgraded[-1]["DuplicateData"].value is True
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_device_scan_discovers_ble_hid_and_filters_noise():
    from bluadio.bluez import AVRCP_UUIDS, HFP_HF, HID_HOGP

    radio = BlueZ()
    found = []
    radio.observers["/a"] = found.append
    radio.scan_include_all["/a"] = True

    # 1. BLE HOGP mouse with static random address + HID UUID
    radio.update(
        "/mouse_uuid",
        {
            "Adapter": "/a",
            "Address": "C2:11:22:33:44:55",
            "AddressType": "random",
            "Name": "MX Mouse",
            "UUIDs": [HID_HOGP],
            "RSSI": -48,
        },
    )
    assert found[-1]["address"] == "C2:11:22:33:44:55"
    assert found[-1]["hid"] is True and found[-1]["rssi"] == -48

    # 2. BLE mouse using RPA + Appearance, with SCAN_RSP arriving after ADV_IND
    found.clear()
    radio.update(
        "/mouse_rpa",
        {
            "Adapter": "/a",
            "Address": "52:11:22:33:44:66",
            "AddressType": "random",
            "RSSI": -52,
        },
    )
    assert not found
    radio.update("/mouse_rpa", {"Name": "BT Mouse", "Appearance": 962})
    assert len(found) == 1
    assert found[0]["address"] == "52:11:22:33:44:66"
    assert found[0]["hid"] is True and found[0]["rssi"] == -52

    # 3. BLE HID detected by BlueZ Icon
    found.clear()
    radio.update(
        "/mouse_icon",
        {
            "Adapter": "/a",
            "Address": "5A:11:22:33:44:77",
            "AddressType": "random",
            "Icon": "input-mouse",
            "RSSI": -60,
        },
    )
    assert len(found) == 1 and found[0]["hid"] is True

    # 4. Audio devices detected by Class, Sink, HFP, AVRCP, Icon, and BLE Appearance
    audio_cases = [
        ("/aud_class", {"Address": "02:10:00:00:00:01", "Class": 0x400}),
        ("/aud_sink", {"Address": "02:10:00:00:00:02", "UUIDs": [SINK]}),
        ("/aud_hfp", {"Address": "02:10:00:00:00:03", "UUIDs": [HFP_HF]}),
        ("/aud_avrcp", {"Address": "02:10:00:00:00:04", "UUIDs": [AVRCP_UUIDS[0]]}),
        (
            "/aud_icon",
            {"Address": "02:10:00:00:00:05", "Icon": "audio-headphones"},
        ),
        (
            "/aud_app",
            {
                "Address": "C2:10:00:00:00:06",
                "AddressType": "random",
                "Appearance": 0x0841,
            },
        ),
    ]
    found.clear()
    for path, extra in audio_cases:
        radio.update(
            path,
            {"Adapter": "/a", "Name": "Audio", "RSSI": -50, **extra},
        )
    assert len(found) == len(audio_cases)
    assert all(item["audio"] is True for item in found)

    # 5. Noise excluded for BOTH random and public addresses without Audio/HID/Paired hints
    found.clear()
    noise_cases = [
        (
            "/mouse_static_no_hint",
            {
                "Address": "D4:11:22:33:44:88",
                "AddressType": "random",
                "Name": "Unnamed Hintless",
            },
        ),
        (
            "/static_mfr",
            {
                "Address": "D5:11:22:33:44:88",
                "AddressType": "random",
                "Name": "Watch",
                "ManufacturerData": {76: b"\x01\x02"},
            },
        ),
        (
            "/phone_rpa",
            {
                "Address": "5A:22:33:44:55:66",
                "AddressType": "random",
                "Name": "Phone",
            },
        ),
        (
            "/beacon",
            {
                "Address": "C8:22:33:44:55:66",
                "AddressType": "random",
            },
        ),
        (
            "/sensor_random",
            {
                "Address": "C9:22:33:44:55:66",
                "AddressType": "random",
                "Name": "Temp Sensor",
                "ServiceData": {"0000fcd2-0000-1000-8000-00805f9b34fb": b"\x40"},
            },
        ),
        (
            "/sensor_public_named",
            {
                "Address": "02:33:44:55:66:01",
                "AddressType": "public",
                "Name": "BLE Sensor",
                "ServiceData": {"0000fcd2-0000-1000-8000-00805f9b34fb": b"\x40"},
            },
        ),
        (
            "/tv_public_mfr",
            {
                "Address": "02:33:44:55:66:02",
                "AddressType": "public",
                "ManufacturerData": {117: b"\x42\x04"},
            },
        ),
        (
            "/classic_phone",
            {
                "Address": "02:33:44:55:66:03",
                "AddressType": "public",
                "Name": "Classic Phone",
                "Class": 0x0200,
            },
        ),
        (
            "/classic_computer",
            {
                "Address": "02:33:44:55:66:04",
                "AddressType": "public",
                "Name": "Laptop",
                "Class": 0x0100,
            },
        ),
    ]
    for path, extra in noise_cases:
        radio.update(path, {"Adapter": "/a", "RSSI": -40, **extra})
    assert not found

    # Paired non-Audio/non-HID device is still included in scope=devices.
    radio.update(
        "/paired_classic_phone",
        {
            "Adapter": "/a",
            "Address": "02:33:44:55:66:05",
            "AddressType": "public",
            "Name": "Paired Phone",
            "Class": 0x0200,
            "Paired": True,
            "RSSI": -45,
        },
    )
    assert len(found) == 1 and found[0]["paired"] is True

    # 6. Classic audio scan still ignores random-address and public pure BLE ads
    found.clear()
    radio.scan_include_all["/a"] = False
    radio.update(
        "/random_audio",
        {
            "Adapter": "/a",
            "Address": "C2:99:88:77:66:55",
            "AddressType": "random",
            "Name": "BLE Speaker",
            "UUIDs": [SINK],
            "RSSI": -45,
        },
    )
    radio.update(
        "/public_ble_ad",
        {
            "Adapter": "/a",
            "Address": "02:99:88:77:66:55",
            "AddressType": "public",
            "Name": "BLE Tag",
            "ManufacturerData": {76: b"\x02\x15"},
            "RSSI": -45,
        },
    )
    assert not found


async def test_bonded_devices_includes_paired_ble_hid():
    from bluadio.bluez import HID_HOGP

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
            "/speaker": {
                DEVICE: {
                    "Address": Variant("s", "02:00:00:00:00:02"),
                    "AddressType": Variant("s", "public"),
                    "Name": Variant("s", "Speaker"),
                    "UUIDs": Variant("as", [SINK]),
                    "Adapter": Variant("o", "/a"),
                    "Paired": Variant("b", True),
                }
            },
            "/mouse": {
                DEVICE: {
                    "Address": Variant("s", "C2:00:00:00:00:03"),
                    "AddressType": Variant("s", "random"),
                    "Name": Variant("s", "BLE Mouse"),
                    "UUIDs": Variant("as", [HID_HOGP]),
                    "Adapter": Variant("o", "/a"),
                    "Paired": Variant("b", True),
                }
            },
        }
    )
    bonded_all = await radio.bonded_devices()
    assert {item["address"] for item in bonded_all} == {
        "02:00:00:00:00:02",
        "C2:00:00:00:00:03",
    }
    speakers = await radio.bonded()
    assert [item[1] for item in speakers] == ["02:00:00:00:00:02"]


async def test_scans_observe_marks_hid_hint_capability():
    from bluadio.runtime import Session
    from bluadio.scans import Scans

    events = []
    session = Session(
        controller="ha",
        token_hash="hash",
        secret=b"\x01" * 32,
        origins=[],
    )
    radio = BlueZ()
    radio.scan = AsyncMock()
    scans = Scans(
        "bridge", radio, lambda: 100.0, lambda: session, lambda *a: events.append(a)
    )
    scans.adapters = {"bt-a": {"available": True, "name": "BT"}}
    sid = scans.start({"bt-a"}, scope="devices")
    scans.observe(
        "bt-a",
        {
            "address": "52:11:22:33:44:66",
            "name": "BT Mouse",
            "sink": False,
            "audio": False,
            "hid": True,
            "uuids": [],
            "rssi": -50,
        },
        only=sid,
    )
    cand = scans.result(sid)["candidates"][0]
    assert cand["capability"] == "bluetooth_device"
    assert "hid_input" in cand["detected_capabilities"]
    await scans.close()


async def test_scan_filter_race_ordering_and_error_retry():
    from bluadio.ledger import Fault

    radio = BlueZ()
    radio.paths = {"bt-a": "/a"}
    entered = asyncio.Event()
    release = asyncio.Event()
    seen: list[str] = []
    first_call = [True]
    fail_once = [False]

    async def call(path, interface, member, sig="", body=None):
        if member == "SetDiscoveryFilter":
            transport = body[0]["Transport"].value
            seen.append(transport)
            if first_call[0]:
                first_call[0] = False
                entered.set()
                await release.wait()
            elif fail_once[0]:
                fail_once[0] = False
                raise Fault("adapter_unavailable", 409)
            else:
                await asyncio.sleep(0)
        return []

    radio.call = call
    # Join scope=devices while initial SetDiscoveryFilter(bredr) is in flight.
    task = asyncio.create_task(radio.scan("bt-a", lambda obs: None, include_all=False))
    await entered.wait()
    radio.set_scan_include_all("bt-a", True)
    release.set()
    await asyncio.sleep(0.02)
    assert seen == ["bredr", "auto"]
    assert radio._applied_include_all["/a"] is True

    # Rapid toggle False -> True -> False stays serialized and lands on bredr.
    seen.clear()
    radio.set_scan_include_all("bt-a", False)
    radio.set_scan_include_all("bt-a", True)
    radio.set_scan_include_all("bt-a", False)
    await asyncio.sleep(0.02)
    assert seen == ["bredr"]
    assert radio._applied_include_all["/a"] is False

    # Transient error leaves _applied_include_all unchanged so retry runs.
    seen.clear()
    fail_once[0] = True
    radio.set_scan_include_all("bt-a", True)
    await asyncio.sleep(0.02)
    assert seen == ["auto"]
    assert radio._applied_include_all["/a"] is False
    radio.set_scan_include_all("bt-a", True)
    await asyncio.sleep(0.02)
    assert seen == ["auto", "auto"]
    assert radio._applied_include_all["/a"] is True

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "/a" not in radio.observers
    assert "/a" not in radio.scan_include_all
    assert "/a" not in radio._applied_include_all
    assert "/a" not in radio._filter_tasks


def test_device_scan_invalidated_rssi_and_hid_boundaries():
    from bluadio.bluez import (
        AUDIO_ICONS,
        AVRCP_UUIDS,
        HFP_HF,
        _is_audio_hint,
        _is_hid_hint,
    )

    assert _is_audio_hint({"Appearance": 0x083F}, []) is False
    assert _is_audio_hint({"Appearance": 0x0840}, []) is True
    assert _is_audio_hint({"Appearance": 0x087F}, []) is True
    assert _is_audio_hint({"Appearance": 0x0880}, []) is False
    assert _is_audio_hint({"Appearance": True}, []) is False
    assert all(_is_audio_hint({"Icon": icon}, []) is True for icon in AUDIO_ICONS)
    assert _is_audio_hint({}, [HFP_HF]) is True
    assert _is_audio_hint({}, [AVRCP_UUIDS[0]]) is True
    assert _is_audio_hint({"Class": 0x400}, []) is True

    assert _is_hid_hint({"Appearance": 0x03BF}, []) is False
    assert _is_hid_hint({"Appearance": 0x03C0}, []) is True
    assert _is_hid_hint({"Appearance": 0x03FF}, []) is True
    assert _is_hid_hint({"Appearance": 0x0400}, []) is False
    assert _is_hid_hint({"Appearance": True}, []) is False
    assert _is_hid_hint({"Class": 0x500}, []) is True

    radio = BlueZ()
    radio.owner = ":1.3"
    found = []
    radio.observers["/a"] = found.append
    radio.scan_include_all["/a"] = True

    # SCAN_RSP metadata arriving before RSSI waits until RSSI is present.
    radio.update(
        "/early",
        {
            "Adapter": "/a",
            "Address": "52:AA:BB:CC:DD:01",
            "AddressType": "random",
            "Name": "Early Mouse",
            "Appearance": 0x03C2,
        },
    )
    assert not found
    radio.update("/early", {"RSSI": -55})
    assert len(found) == 1
    assert found[0]["name"] == "Early Mouse" and found[0]["hid"] is True

    # Paired BLE device with RSSI emits; without RSSI does not emit.
    found.clear()
    radio.update(
        "/paired_no_rssi",
        {
            "Adapter": "/a",
            "Address": "52:AA:BB:CC:DD:02",
            "AddressType": "random",
            "Name": "Paired No RSSI",
            "Paired": True,
        },
    )
    assert not found
    radio.update("/paired_no_rssi", {"RSSI": -61})
    assert len(found) == 1 and found[0]["paired"] is True

    # Classic Peripheral Class=0x500 marks hid=True.
    found.clear()
    radio.update(
        "/classic_hid",
        {
            "Adapter": "/a",
            "Address": "02:AA:BB:CC:DD:03",
            "AddressType": "public",
            "Name": "Classic KB",
            "Class": 0x500,
            "RSSI": -50,
        },
    )
    assert len(found) == 1 and found[0]["hid"] is True

    # Invalidated RSSI clears cached value so subsequent metadata-only updates do not emit.
    found.clear()
    radio.handle(
        Message(
            message_type=MessageType.SIGNAL,
            path="/classic_hid",
            interface="org.freedesktop.DBus.Properties",
            member="PropertiesChanged",
            signature="sa{sv}as",
            body=[DEVICE, {}, ["RSSI"]],
            sender=":1.3",
        )
    )
    radio.handle(
        Message(
            message_type=MessageType.SIGNAL,
            path="/classic_hid",
            interface="org.freedesktop.DBus.Properties",
            member="PropertiesChanged",
            signature="sa{sv}as",
            body=[DEVICE, {"Name": Variant("s", "Classic KB 2")}, []],
            sender=":1.3",
        )
    )
    assert not found


async def test_bonded_devices_sets_hid_hint_without_uuids():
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
            "/mouse_appearance": {
                DEVICE: {
                    "Address": Variant("s", "52:00:00:00:00:04"),
                    "AddressType": Variant("s", "random"),
                    "Name": Variant("s", "BT Mouse"),
                    "Appearance": Variant("q", 0x03C2),
                    "Adapter": Variant("o", "/a"),
                    "Paired": Variant("b", True),
                }
            },
            "/other": {
                DEVICE: {
                    "Address": Variant("s", "02:00:00:00:00:05"),
                    "AddressType": Variant("s", "public"),
                    "Name": Variant("s", "Other"),
                    "Adapter": Variant("o", "/a"),
                    "Paired": Variant("b", True),
                }
            },
        }
    )
    bonded = {item["address"]: item for item in await radio.bonded_devices()}
    assert bonded["52:00:00:00:00:04"]["hid"] is True
    assert bonded["02:00:00:00:00:05"]["hid"] is False
