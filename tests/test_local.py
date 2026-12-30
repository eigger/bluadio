import asyncio
import io
import json
import os
import pty
import tempfile
import termios
import time
import wave
from pathlib import Path

import pytest
from test_proxy import Fake, lab, lease  # noqa: F401

from bluadio import cli
from bluadio.bluez import SINK, BlueZ, ending
from bluadio.ledger import Fault
from bluadio.local import Local, feeder, pick, tone
from bluadio.runtime import Database, Runtime
from bluadio.terminal import Keys, converse, describe, hide

ROOM = "12:34:56:78:90:AB"


class Radio(Fake):
    def __init__(self):
        super().__init__()
        self.bonds = {}
        self.dropped = []

    async def scan(self, a, observe):
        self.started.append(a)
        observe({"address": "02:00:00:00:00:01", "sink": False, "audio": False})
        observe({"address": ROOM, "name": "Room", "sink": False, "audio": True})
        await asyncio.Event().wait()

    async def bonded(self):
        return [(a, *b) for a, b in self.bonds.items()]

    async def pair(self, a, address, valid):
        await super().pair(a, address, valid)
        self.bonds[a] = (address, "Room", False)
        return True

    async def disconnect(self, a, address):
        self.dropped.append((a, address))
        return self.confirm


class Audio:
    def __init__(self):
        self.calls = []
        self.report = None
        self.stopped = []

    async def command(self, sid, a, address, cmd, args, valid, report):
        self.calls.append((cmd, args))
        self.report = report
        return {"playback": "playing"} if cmd == "play_url" else {}

    def progress(self, sid):
        return {}

    async def stop(self, sid):
        self.stopped.append(sid)


@pytest.fixture
async def desk(lab, tmp_path):  # noqa: F811
    x = await lab()
    x.radio = x.p.radio = Radio()
    x.audio = Audio()
    x.p.runtime = type(x.p.runtime)(
        x.p.runtime.store, x.p.runtime.clock, x.radio, x.audio
    )
    x.local = Local(x.p)
    # A short path. Unix sockets allow about 100 characters.
    with tempfile.TemporaryDirectory() as folder:
        x.socket = Path(folder) / "s"

        async def handle(reader, writer):
            await x.local.serve(json.loads(await reader.readline()), reader, writer)
            writer.close()

        async with await asyncio.start_unix_server(handle, path=x.socket):
            x.lines = []

            def start(do, target="", **extra):
                body = {"do": do, "target": target, **extra}
                return asyncio.create_task(converse(x.socket, body, x.lines.append))

            x.start = start
            yield x
            await x.local.close()


async def until(check):
    async with asyncio.timeout(3):
        while not check():
            await asyncio.sleep(0.005)


async def test_pair_test_sound_and_remove(desk):
    x = desk
    assert await x.start("pair", "room") is None
    assert len(x.radio.pairs) == 1 and "Paired: 90:AB  Room" in x.lines
    assert not any("00:01" in line for line in x.lines)
    assert await x.start("speakers") is None
    assert x.lines[-1] == "90:AB  Room"

    run = x.start("test", "90:ab", volume=0.4)
    await until(lambda: "Playing" in x.lines)
    cmd, args = x.audio.calls[0]
    assert cmd == "play_url" and args["volume"] == 0.4 and callable(args["feed"])
    assert x.p.busy()
    x.audio.report({"ended": True, "error_code": None})
    assert await run is None
    assert x.lines[-2:] == ["Playback finished", "Disconnected"]
    assert not x.p.busy() and len(x.radio.dropped) == 1 and x.audio.stopped

    assert await x.start("remove", "Room") is None
    assert len(x.radio.removed) == 1
    # Nothing here may change what Home Assistant owns.
    for table in ("leases", "generations", "routes", "requests"):
        assert not x.p.db.execute(f"SELECT * FROM {table}").fetchall()


async def test_home_assistant_and_terminal_wait_for_each_other(desk):
    x = desk
    x.radio.bonds["onboard"] = (ROOM, "Room", False)
    body = lease(x)
    x.p.acquire(body, x.controller)
    assert await x.start("test") == "busy"
    assert not x.radio.connections
    x.p.release(x.p.book.get(body["lease_id"]))

    run = x.start("connect")
    await until(lambda: "Connected" in x.lines)
    later = lease(x, 5)
    with pytest.raises(Fault, match="busy"):
        x.p.acquire(later, x.controller)
    # The other adapter stays free.
    x.p.acquire(lease(x, 2, adapter_id="usb"), x.controller)
    assert await x.start("stop") is None
    assert await run == "cancelled" and x.lines.count("Disconnected") == 1
    # The refused generation is still usable.
    for held in x.p.book.live():
        x.p.release(held)
    assert x.p.acquire(later, x.controller)["generation"] == 5


async def test_lost_terminal_and_unconfirmed_disconnect(desk, monkeypatch):
    x = desk
    x.radio.bonds["onboard"] = (ROOM, "Room", False)
    reader, writer = await asyncio.open_unix_connection(x.socket)
    writer.write(b'{"do": "connect"}\n')
    await until(lambda: x.radio.connections)
    writer.close()
    await until(lambda: not x.p.local)
    assert x.radio.dropped == [("onboard", ROOM)]

    monkeypatch.setattr("bluadio.local.LEAVE", 0.05)
    x.radio.confirm = False
    run = x.start("connect")
    await until(lambda: "Connected" in x.lines)
    await x.start("stop")
    assert await run == "not_released"
    assert x.p.local == {"onboard"}
    assert await x.start("connect") == "busy"
    # Confirmed later, without a restart.
    x.radio.confirm = True
    await until(lambda: not x.p.local)
    assert not x.local.leaving


async def test_late_link_drop_and_cancel_during_clean_up(desk):
    x = desk
    x.radio.bonds["onboard"] = (ROOM, "Room", False)
    x.radio.confirm = False
    run = x.start("test")
    await until(lambda: "Playing" in x.lines)
    x.audio.report({"ended": True, "error_code": None})
    await until(lambda: x.radio.dropped)
    # The first cancellation arrives while the speaker is still leaving.
    stop = x.start("stop")
    await asyncio.sleep(0.05)
    assert x.p.local == {"onboard"} and not run.done()
    x.radio.confirm = True
    assert await stop is None
    assert await run == "cancelled" and x.lines.count("Disconnected") == 0
    assert not x.p.local and x.audio.stopped


async def test_cancelled_removal_keeps_the_adapter_until_answered(desk):
    x = desk
    x.radio.bonds["onboard"] = (ROOM, "Room", False)
    answer = asyncio.Event()
    asked = asyncio.Event()

    async def remove(a, address):
        asked.set()
        await answer.wait()
        raise TimeoutError

    x.radio.remove = remove
    reader, writer = await asyncio.open_unix_connection(x.socket)
    writer.write(b'{"do": "remove", "target": "Room"}\n')
    await asked.wait()
    writer.close()
    await asyncio.sleep(0.05)
    assert x.p.local == {"onboard"}
    answer.set()
    await until(lambda: not x.local.tasks)
    assert x.p.local == {"onboard"} and await x.start("test") == "busy"


async def test_existing_connection_and_failures(desk):
    x = desk
    x.radio.bonds["onboard"] = (ROOM, "Room", True)
    run = x.start("test")
    await until(lambda: "Playing" in x.lines)
    x.audio.report({"ended": True, "error_code": "sink_missing"})
    assert await run == "sink_missing"
    assert not x.radio.dropped and not x.p.busy()

    assert await x.start("play", source="/nowhere.mp3") == "file_unreadable"
    assert await x.start("play", source="") == "invalid_argument"
    assert await x.start("test", "Kitchen") == "not_paired"
    assert await x.start("test", volume=2) == "invalid_argument"
    assert await x.start("unknown") == "invalid_argument"

    async def silent(a, address, valid):
        raise TimeoutError

    async def gone():
        raise Fault("disconnected")

    bonded, x.radio.bonded = x.radio.bonded, gone
    assert await x.start("speakers") == "adapter_unavailable"
    x.radio.bonded = bonded

    x.radio.connect = silent
    assert await x.start("connect") == "unknown_result"
    assert x.p.local == {"onboard"}


async def test_registered_speaker_is_kept(desk):
    x = desk
    x.radio.bonds["onboard"] = (ROOM, "Room", False)
    body = json.dumps({"adapter_id": "onboard", "name": "Bedroom"})
    with x.p.db:
        x.p.db.execute("INSERT INTO routes VALUES('s','d',?,?,0)", (body, ROOM.lower()))
    try:
        assert await x.start("remove", "bedroom") == "registered"
        assert not x.radio.removed
        await x.start("speakers")
        assert x.lines[-1] == "90:AB  Room  Home Assistant: Bedroom"
    finally:
        with x.p.db:
            x.p.db.execute("DELETE FROM routes")


async def test_scan_and_monitor(desk):
    x = desk
    watch = x.start("monitor")
    await until(lambda: x.local.monitors)
    x.local.tap(
        "speaker.updated", {"name": "R", "lease_id": "secret", "device_key": "k"}
    )
    await until(lambda: any("speaker.updated" in line for line in x.lines))
    assert not any("secret" in line for line in x.lines)
    x.local.seen.clear()
    search = x.local.search
    x.local.search = lambda a, seconds, *r, **k: search(a, 0.05, *r, **k)
    assert await x.start("scan") is None
    assert sum("Room" in line for line in x.lines) == 2  # One for each adapter.
    assert await x.start("scan", all=True) is None
    assert any("(not a speaker)" in line for line in x.lines)
    assert not x.p.busy()
    await x.local.close()
    assert await watch == "cancelled"
    assert await x.start("speakers") == "cancelled"


async def test_keys_reach_the_player(desk):
    x = desk
    x.radio.bonds["onboard"] = (ROOM, "Room", False)
    reader, writer = await asyncio.open_unix_connection(x.socket)
    writer.write(b'{"do": "test"}\n')
    await until(lambda: x.audio.calls)
    stops = []

    def send(command, args):
        writer.write(json.dumps({"command": command, **args}).encode() + b"\n")

    keys = Keys(send, lambda: stops.append(1), 0.98)
    for key in "p +-mq?":
        keys.press(key)
    await until(lambda: len(x.audio.calls) == 6)
    assert x.audio.calls[1:] == [
        ("pause", {}),
        ("resume", {}),
        ("volume_set", {"volume": 1}),
        ("volume_set", {"volume": 0.95}),
        ("mute_set", {"muted": True}),
    ]
    assert stops == [1]
    writer.close()
    await until(lambda: not x.p.local)


async def test_service_stops_with_a_terminal_that_never_reads(monkeypatch):
    made = []

    class Seen(Local):
        def __init__(self, proxy):
            super().__init__(proxy)
            made.append(self)

    monkeypatch.setattr(cli, "Local", Seen)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)
        db = Database(path / "state.sqlite")
        stop = asyncio.Event()
        runtime = Runtime(db, time.monotonic, Radio(), Audio())
        service = asyncio.create_task(
            cli.serve(runtime, stop, path, "127.0.0.1", 0, db)
        )
        await until(lambda: (path / "control.sock").exists() or service.done())
        reader, writer = await asyncio.open_unix_connection(
            path / "control.sock", limit=1024
        )
        writer.write(b'{"do": "monitor"}\n')
        await until(lambda: made[0].monitors)
        for _ in range(20000):
            made[0].tap("event", {"text": "x" * 100})
        stop.set()
        async with asyncio.timeout(8):
            await service
        writer.close()
        db.db.close()


async def test_real_terminal(desk, monkeypatch):
    x = desk
    x.radio.bonds["onboard"] = (ROOM, "Room", False)
    ours, theirs = pty.openpty()
    with os.fdopen(theirs) as stdin:
        monkeypatch.setattr("sys.stdin", stdin)
        before = termios.tcgetattr(stdin)
        run = x.start("test")
        await until(lambda: "Playing" in x.lines)
        os.write(ours, b"p+")
        await until(lambda: len(x.audio.calls) == 3)
        assert [c for c, _ in x.audio.calls[1:]] == ["pause", "volume_set"]
        os.write(ours, b"q")
        assert await run is None
        assert x.lines[-1] == "Disconnected"
        assert termios.tcgetattr(stdin) == before
    os.close(ours)


def test_text():
    assert hide(f"dev {ROOM} x") == "dev **:**:**:**:90:AB x"
    assert hide("/hci0/dev_12_34_56_78_90_AB") == "/hci0/dev_**:**:**:**:90_AB"
    assert ending("/org/bluez/hci0/dev_12_34_56_78_90_AB") == "90:AB"
    name = describe(
        {"event": "speaker", "id": "90:AB", "name": "a\x1b[2J", "connected": False}
        | {"home_assistant": None}
    )
    assert "\x1b" not in name
    entries = [
        {"id": "90:AB", "name": "Room", "address": "1"},
        {"id": "90:AC", "name": "Room 2", "address": "2"},
    ]
    assert pick("room", entries)["address"] == "1"
    assert pick("90:ac", entries)["address"] == "2"
    with pytest.raises(Fault, match="ambiguous"):
        pick("oom", entries)
    with wave.open(io.BytesIO(tone())) as sound:
        assert sound.getnframes() == 3 * sound.getframerate()


async def test_file_source(tmp_path):
    (tmp_path / "a.mp3").write_bytes(b"x" * 100000)
    got = []

    async def write(chunk):
        got.append(chunk)

    await feeder(str(tmp_path / "a.mp3"))(write)
    assert sum(map(len, got)) == 100000
    with pytest.raises(Fault, match="file_unreadable"):
        feeder(str(tmp_path))


async def test_bonded_and_cancelled_pair():
    radio = BlueZ()
    radio.agent = True

    async def nothing():
        radio.paths = {"a": "/hci0"}
        radio.devices = {
            "/1": {"Adapter": "/hci0", "Address": ROOM, "Paired": True}
            | {"UUIDs": [SINK], "Name": "Room"},
            "/2": {"Adapter": "/hci0", "Address": ROOM, "Paired": False},
        }

    radio.adapters = nothing
    assert await radio.bonded() == [("a", ROOM, "Room", False)]

    calls = []
    failed = asyncio.Event()

    async def call(path, interface, member, *rest, limit=None):
        calls.append(member)
        if member == "Pair":
            await failed.wait()
            raise Fault("pairing_rejected")
        failed.set()

    async def device(a, address):
        return "/d", {}

    radio.call = call
    radio.device = device
    task = asyncio.create_task(radio.pair("a", ROOM, lambda: True))
    await until(lambda: calls)
    task.cancel()
    async with asyncio.timeout(1):
        with pytest.raises(asyncio.CancelledError):
            await task
    assert calls == ["Pair", "CancelPairing"]
