"""Play through real MPV, PipeWire and WirePlumber into virtual speakers.

Everything runs on a private D-Bus and runtime directory. Pass a directory with
unpacked PipeWire packages, or nothing to use the installed ones. Device objects
are simulated: this does not exercise Bluetooth radio or A2DP.
"""

import array
import asyncio
import contextlib
import importlib
import io
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path
from types import SimpleNamespace

from aiohttp import web

from bluadio import graph as graphs
from bluadio.graph import DEVICE, NODE, Graph
from bluadio.ledger import Fault
from bluadio.local import Local
from bluadio.player import Player
from bluadio.proxy import Proxy
from bluadio.runtime import Database, Runtime, Session

SPEAKERS = {"A": "00:00:00:00:00:0A", "B": "00:00:00:00:00:0B"}
ADAPTER = "/org/bluez/hci0"
apply = Graph.apply
sys.path.insert(0, str(Path(__file__).parent.parent / "tests"))


def simulated(self, changes):
    for n, name in enumerate((*SPEAKERS, "L")):
        self.objects[90000 + n] = {
            "type": DEVICE,
            "info": {"props": {"api.bluez5.path": f"{ADAPTER}/dev_{name}"}},
        }
    apply(self, changes)


graphs.Graph.apply = simulated


def tone(seconds, rate=48000, frequency=440):
    out = io.BytesIO()
    with wave.open(out, "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(rate)
        samples = array.array("h")
        for i in range(int(seconds * rate)):
            samples.extend(
                [int(20000 * math.sin(i * 2 * math.pi * frequency / rate))] * 2
            )
        f.writeframes(samples.tobytes())
    return out.getvalue()


def setup(root, home):
    libs = next(root.glob("usr/lib/*-linux-gnu"))
    os.environ.pop("PIPEWIRE_REMOTE", None)
    os.environ.update(
        XDG_RUNTIME_DIR=str(home),
        XDG_CONFIG_HOME=str(home / "config"),
        XDG_STATE_HOME=str(home / "state"),
        HOME=str(home),
    )
    base = home / "wireplumber"
    conf = base / "wireplumber.conf.d"
    conf.mkdir(parents=True)
    data = root / "usr/share/wireplumber"
    (base / "wireplumber.conf").write_bytes((data / "wireplumber.conf").read_bytes())
    os.environ["WIREPLUMBER_CONFIG_DIR"] = str(base)
    conf.joinpath("test.conf").write_text(
        "wireplumber.profiles = { policy = {"
        " support.snapd-permission-prompting = disabled"
        " script.client.access-snap = disabled } }\n"
    )
    if root != Path("/"):
        os.environ.update(
            PATH=f"{root}/usr/bin:" + os.environ["PATH"],
            LD_LIBRARY_PATH=str(libs),
            PIPEWIRE_MODULE_DIR=str(libs / "pipewire-0.3"),
            PIPEWIRE_CONFIG_DIR=str(root / "usr/share/pipewire"),
            WIREPLUMBER_MODULE_DIR=str(libs / "wireplumber-0.5"),
            WIREPLUMBER_DATA_DIR=str(data),
        )


class Lab:
    def __init__(self, stack, home):
        self.stack = stack
        self.home = home
        self.nodes = {}
        self.seen = []
        self.graph = Graph()
        self.hits = []
        self.ends = []

    async def daemon(self, name, *args):
        log = self.stack.enter_context((self.home / f"{name}.log").open("wb"))
        p = await asyncio.create_subprocess_exec(
            name, *args, stdin=asyncio.subprocess.PIPE, stdout=log, stderr=log
        )

        async def end():
            if p.returncode is None:
                p.kill()
            await p.wait()

        self.stack.push_async_callback(end)
        return p

    async def sink(self, name, n, **extra):
        props = {
            "factory.name": "support.null-audio-sink",
            "node.name": f"bluez_output.{name}.1",
            "media.class": "Audio/Sink",
            "audio.position": "FL,FR",
            "device.id": 90000 + n,
            "api.bluez5.address": SPEAKERS.get(name, "00:00:00:00:00:1C"),
            "api.bluez5.profile": "a2dp-sink",
            "monitor.channel-volumes": True,
            **extra,
        }
        # The node lives exactly as long as this client.
        p = await self.daemon("pw-cli")
        text = " ".join(f'{k}="{v}"' for k, v in props.items())
        p.stdin.write(f"create-node adapter {{ {text} }}\n".encode())
        await p.stdin.drain()
        self.nodes[name] = p
        await self.until(lambda: self.id(props["node.name"]))

    def id(self, name):
        return next(
            (i for i, p in self.graph.props(NODE) if p.get("node.name") == name), None
        )

    def record(self):
        nodes = dict(self.graph.props(NODE))
        links = {
            (p["bluadio.playback"], nodes.get(x, {}).get("node.name", x))
            for i, p in nodes.items()
            if p.get("bluadio.playback")
            for x in self.graph.peers(i)
        }
        self.seen.append(links)

    async def until(self, ok, seconds=8):
        async with asyncio.timeout(seconds):
            while not ok():
                await asyncio.sleep(0.02)

    def targets(self, since=0):
        return {name for links in self.seen[since:] for _, name in links}

    async def play(self, player, speaker, url, valid=lambda: True, **args):
        return await player.command(
            speaker,
            "adapter",
            SPEAKERS.get(speaker, "00:00:00:00:00:1C"),
            "play_url",
            {"url": url, "volume": 1, "muted": False, **args},
            valid,
            lambda e: self.ends.append((speaker, e)),
        )

    def ended(self, speaker):
        return [e for s, e in self.ends if s == speaker and e.get("ended")]

    async def level(self, speaker, seconds=0.6):
        """Peak reaching a virtual speaker, measured at its monitor."""
        target = "bluez_output." + speaker + ".1"
        p = await asyncio.create_subprocess_exec(
            "pw-cat",
            "--record",
            "--raw",
            "--format=s16",
            "--rate=48000",
            "--channels=2",
            f"--target={target}",
            "--properties={ stream.capture.sink=true node.dont-fallback=true node.linger=true }",
            "-",
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            data = b""
            async with asyncio.timeout(5):
                while len(data) < 48000 * 4 * seconds:
                    chunk = await p.stdout.read(65536)
                    assert chunk, "Monitor recording ended early"
                    data += chunk
        finally:
            if p.returncode is None:
                p.kill()
            await p.wait()
        half = len(data) // 8 * 4
        return max(map(abs, array.array("h", data[half : len(data) // 4 * 4])))


async def refuses(code, call):
    try:
        await call
    except Fault as exc:
        assert exc.code == code, (exc.code, code)
    else:
        raise AssertionError(f"Accepted instead of {code}")


async def orphan(root, url):
    """A separate service process, killed without any chance to clean up."""
    player = Player(lambda a: ADAPTER, lambda: [url.rsplit("/", 1)[0]])
    lab = Lab(None, None)
    await lab.play(player, "B", url)
    print(player.active["B"].process.pid, flush=True)
    os.kill(os.getpid(), signal.SIGKILL)


async def service(lab, base):
    """The complete command path. Only the radio is simulated."""
    fake = importlib.import_module("test_proxy")
    SPEAKERS["P"] = "12:34:56:78:90:AB"
    await lab.sink("P", 2)
    controller = fake.uid()
    db = Database(lab.home / "state.sqlite")
    lab.stack.callback(db.db.close)
    db.save(Session(controller, bytes(32), "test", [base]))
    radio = fake.Fake()
    events = []
    player = Player(lambda a: ADAPTER, lambda: [base])
    p = Proxy(
        Runtime(db, time.monotonic, radio, player),
        lambda kind, data: events.append((kind, dict(data))),
    )
    await p.refresh()
    x = SimpleNamespace(p=p, radio=radio, controller=controller, db=db)
    first = await fake.register(x)
    radio.connections.clear()
    second, third = (
        dict(first, lease_id=fake.uid(), request_id=fake.uid(), generation=n)
        for n in (3, 4)
    )
    for grant, url, code in (
        (first, base + "/short", None),
        (second, base + "/blip", None),
        (third, "http://localhost:1/x", "origin_denied"),
    ):
        events.clear()
        p.acquire(grant, controller)
        body = dict(fake.command(grant), args={"url": url, "volume": 1, "muted": False})
        p.command(grant["speaker_id"], body)
        lid = grant["lease_id"]
        await lab.until(lambda lid=lid: p.book.get(lid)["status"] == "released")
        assert p.book.request(body["request_id"])["error_code"] == code
        assert p.speaker(grant["speaker_id"])["error_code"] == code
        states = [
            d["playback"]
            for k, d in events
            if k == "speaker.updated" and d["lease_id"] == lid
        ]
        assert states == ([] if code else ["buffering", "playing", "idle"]), states
        assert [d["status"] for k, d in events if k == "lease.updated"] == [
            "active",
            "draining",
            "released",
        ]
    assert len(radio.connections) == 2 and not player.active
    await p.stop()


async def terminal(lab):
    """The sound of local commands reaches the chosen speaker and nothing else."""
    fake = importlib.import_module("test_proxy")
    db = Database(lab.home / "terminal.sqlite")
    lab.stack.callback(db.db.close)
    radio = fake.Fake()

    async def bonded():
        return [("onboard", SPEAKERS["B"], "B", False)]

    radio.bonded = bonded
    player = Player(lambda a: ADAPTER, list)
    p = Proxy(Runtime(db, time.monotonic, radio, player), lambda *a: None)
    await p.refresh()
    local = Local(p)
    file = lab.home / "sound.wav"
    file.write_bytes(tone(1.5))
    # A Raspberry Pi can need several seconds for the first start.
    slow = lab.home / "slow"
    slow.mkdir()
    (slow / "mpv").write_text(f'#!/bin/sh\nsleep 4\nexec {shutil.which("mpv")} "$@"\n')
    (slow / "mpv").chmod(0o755)
    before = os.environ["PATH"]
    os.environ["PATH"] = f"{slow}:{before}"
    mark = len(lab.seen)
    for request in (
        {"do": "test", "target": "B", "volume": 1},
        {"do": "play", "target": "B", "volume": 1, "source": str(file)},
    ):
        events = []
        task = asyncio.create_task(
            local.perform(request, asyncio.Queue(), lambda **e: events.append(e))
        )
        await lab.until(lambda: any("playback" in e for e in events) or task.done())
        assert await lab.level("B", 0.4) > 500 and await lab.level("A", 0.2) == 0
        await task
        assert [e["event"] for e in events][-2:] == ["finished", "disconnected"]
        assert not player.active and not p.busy()
        os.environ["PATH"] = before
    assert lab.targets(mark) == {"bluez_output.B.1"}, lab.targets(mark)
    await p.stop()
    print("ok terminal test sound and file")


async def memory_check(lab, player, url):
    """Measure aggregate MPV RSS and check each virtual output under load."""
    for n, name in enumerate("CD", 2):
        SPEAKERS[name] = f"00:00:00:00:00:0{name}"
        await lab.sink(name, n)
    try:
        for count in (1, 2, 4):
            names = "ABCD"[:count]
            for name in names:
                if name not in player.active:
                    await lab.play(player, name, url)
            await lab.until(
                lambda: all(
                    (player.progress(n).get("seekable") or [0, 0])[1] > 160
                    for n in names
                ),
                seconds=20,
            )
            for name in names:
                await player.command(
                    name, "", "", "seek", {"position": 145}, None, None
                )
            await asyncio.sleep(2)
            levels = await asyncio.gather(*(lab.level(n) for n in names))
            assert min(levels) > 100 and not any(lab.ended(n) for n in names)
            rss = 0
            for name in names:
                pid = player.active[name].process.pid
                status = Path(f"/proc/{pid}/status").read_text()
                rss += int(re.search(r"VmRSS:\s+(\d+)", status)[1])
            print(
                f"{count} virtual outputs, total MPV RSS {rss / 1024:.1f} MiB",
                flush=True,
            )
    finally:
        for name in tuple(player.active):
            await player.stop(name)


async def scenarios(lab):
    media = {
        "/blip": tone(0.01),
        "/short": tone(0.24),
        "/duck": tone(3, frequency=880),
        "/long": tone(60),
        "/m3u": b"#EXTM3U\n#EXTINF:1,x\nhttp://127.0.0.1:{port}/trap\n",
        "/hls": b"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nhttp://127.0.0.1:{port}/trap\n#EXT-X-ENDLIST\n",
        "/concat": b"ffconcat version 1.0\nfile http://127.0.0.1:{port}/trap\n",
        "/pls": b"[playlist]\nFile1=http://127.0.0.1:{port}/trap\n",
        "/junk": b"not audio" * 1000,
    }
    for kind, codec in (("mp3", "libmp3lame"), ("ogg", "libopus"), ("flac", "flac")):
        media["/" + kind] = subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-i", "-", "-c:a", codec, "-f", kind, "-"],
            input=media["/short"],
            capture_output=True,
            check=True,
        ).stdout

    for kind, codec in (("mp3", "libmp3lame"), ("ogg", "libopus"), ("flac", "flac")):
        file = lab.home / f"long.{kind}"
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-i", "-", "-c:a", codec, str(file)],
            input=media["/long"],
            check=True,
        )
        media["/" + file.name] = file.read_bytes()

    async def serve(r):
        lab.hits.append(r.path)
        if r.path in ("/401", "/403", "/404"):
            return web.Response(status=int(r.path[1:]))
        if r.path == "/away":
            raise web.HTTPFound(f"http://localhost:{port}/trap")
        if r.path == "/near":
            raise web.HTTPFound("/short")
        if r.path == "/cut":
            reply = web.StreamResponse(headers={"Content-Length": "9000000"})
            reply.content_type = "audio/wav"
            await reply.prepare(r)
            await reply.write(media["/long"][:1500000])
            await asyncio.sleep(1.5)
            r.transport.close()
            return reply
        body = media[r.path].replace(b"{port}", str(port).encode())
        return web.Response(body=body, content_type="audio/mpeg")

    app = web.Application()
    if "--memory" in sys.argv:
        file = lab.home / "memory.wav"
        subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:sample_rate=48000",
                "-ac",
                "2",
                "-t",
                "400",
                str(file),
            ],
            check=True,
        )

        async def large(request):
            return web.FileResponse(file)

        app.router.add_get("/memory", large)
    app.router.add_get("/{x}", serve)
    runner = web.AppRunner(app)
    await runner.setup()
    lab.stack.push_async_callback(runner.cleanup)
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    port = runner.addresses[0][1]
    base = f"http://127.0.0.1:{port}"
    player = Player(lambda a: ADAPTER, lambda: [base])

    if "--memory" in sys.argv:
        await memory_check(lab, player, base + "/memory")
        return

    async def finish():
        for s in tuple(player.active):
            await player.stop(s)
        lab.ends.clear()

    # A is the default output. Every playback below that names B must avoid it.
    for path in ("/short", "/short", "/mp3", "/ogg", "/flac", "/near"):
        n = len(lab.ended("B"))
        await lab.play(player, "B", base + path)
        await lab.until(lambda n=n: len(lab.ended("B")) > n)
        assert lab.ended("B")[-1]["error_code"] is None, path
    assert lab.targets() == {"bluez_output.B.1"}, lab.targets()
    await finish()
    print("ok short formats, repeat and approved redirect")
    await terminal(lab)

    for path, code in (
        ("/401", "media_unauthorized"),
        ("/403", "media_unauthorized"),
        ("/404", "playback_failed"),
        ("/away", "origin_denied"),
        ("/junk", "unsupported_media"),
        ("/m3u", "unsupported_media"),
        ("/hls", "unsupported_media"),
        ("/concat", "unsupported_media"),
        ("/pls", "unsupported_media"),
    ):
        try:
            await refuses(code, lab.play(player, "B", base + path))
        except AssertionError as exc:
            raise AssertionError(path, *exc.args) from None
    assert "/trap" not in lab.hits
    await finish()
    print("ok denied sources, playlists never opened")

    start = time.monotonic()
    await refuses("sink_missing", lab.play(player, "C", base + "/short"))
    assert lab.hits.count("/short") == 2 + 1 and time.monotonic() - start < 12
    await finish()
    print("ok absent speaker")

    await lab.play(player, "B", base + "/long", volume=1)
    original = player.active["B"]
    for mode in ("Voice", "Bass", "Flat"):
        await player.command(
            "B", "", "", "sound_mode", {"sound_mode": mode}, None, None
        )
        assert await lab.level("B") > 0
    await player.command(
        "B", "", "", "announce", {"url": base + "/short"}, lambda: True, None
    )
    assert player.active["B"] is original and not player.overlays
    print("ok filters and announcement resume on the same decoder")
    loud = await lab.level("B")
    assert loud > 15000 and await lab.level("A") == 0, loud
    speech = asyncio.create_task(
        player.command(
            "B",
            "",
            "",
            "announce",
            {
                "url": base + "/duck",
                "mode": "duck",
                "duck_ratio": 0.5,
                "announcement_volume": 0.5,
                "fade_ms": 120,
            },
            lambda: True,
            None,
        )
    )
    await lab.until(lambda: "B" in player.overlays)
    await player.overlays["B"].ready
    reduced = await lab.level("B")
    # Two half-volume tones (440 and 880 Hz) peak above either alone.
    assert loud * 0.16 < reduced < loud * 0.3, reduced
    assert original.snapshot()["volume"] == 1 and not original.values["pause"]
    await speech
    assert await lab.level("B") > 15000 and player.active["B"] is original
    print("ok ducking and restoration measured at the speaker")
    await player.command("B", "", "", "volume_set", {"volume": 0.5}, None, None)
    quiet = await lab.level("B")
    assert 100 < quiet < loud / 4, quiet
    await player.command("B", "", "", "mute_set", {"muted": True}, None, None)
    assert await lab.level("B") == 0
    await player.command("B", "", "", "mute_set", {"muted": False}, None, None)
    await lab.until(lambda: player.progress("B")["duration"])
    early = player.progress("B")
    assert abs(early["duration"] - 60) < 0.1 and early["position"] > 0.5, early
    r = await player.command("B", "", "", "pause", {}, None, None)
    assert r["playback"] == "paused" and await lab.level("B") == 0
    held = player.progress("B")["position"]
    await asyncio.sleep(1.2)
    assert early["position"] <= held == player.progress("B")["position"]
    assert not lab.ended("B")
    await player.command("B", "", "", "resume", {}, None, None)
    assert await lab.level("B") > 100
    await lab.play(player, "B", base + "/short")
    await lab.until(lambda: lab.ended("B"))
    assert len(lab.ended("B")) == 1
    await finish()
    print("ok volume, mute, pause and replacement measured at the speaker")

    for path in ("/long.mp3", "/long.ogg", "/long.flac"):
        await lab.play(player, "B", base + path)
        seen = set()

        def length(seen=seen):
            seen.add(player.progress("B")["duration"])
            return seen - {None}

        await lab.until(length)
        await asyncio.sleep(1)
        length()
        assert all(abs(d - 60) < 0.2 for d in seen - {None}), (path, seen)
        for target in (40, 5):
            await player.command("B", "", "", "seek", {"position": target}, None, None)
            assert await lab.level("B") > 100, (path, target)
            at = player.progress("B")["position"]
            assert target < at < target + 3, (path, target, at)
    await player.command("B", "", "", "pause", {}, None, None)
    await player.command("B", "", "", "seek", {"position": 30}, None, None)
    assert await lab.level("B") == 0
    assert abs(player.progress("B")["position"] - 30) < 0.1
    await refuses(
        "seek_range", player.command("B", "", "", "seek", {"position": 500}, None, None)
    )
    await player.command("B", "", "", "resume", {}, None, None)
    assert await lab.level("B") > 100 and not lab.ended("B")
    assert 30 < player.progress("B")["position"] < 33
    await player.command("B", "", "", "seek", {"position": 58}, None, None)
    await lab.until(lambda: lab.ended("B"))
    assert lab.ended("B")[-1]["error_code"] is None
    assert await lab.level("A", 0.2) == 0
    await finish()
    print("ok position, duration and seeking")

    await lab.play(player, "B", base + "/cut")
    await lab.until(lambda: lab.ended("B"))
    assert lab.ended("B")[0]["error_code"] == "playback_failed"
    await finish()
    print("ok interrupted source")

    await lab.play(player, "A", base + "/long")
    await lab.play(player, "B", base + "/long")
    mark = len(lab.seen)
    b = player.active["B"].token
    lab.nodes["B"].kill()
    await lab.until(lambda: lab.ended("B"))
    assert lab.ended("B")[0]["error_code"] == "sink_missing"
    await asyncio.sleep(1)
    leaked = {
        n
        for links in lab.seen[mark:]
        for t, n in links
        if t == b and n != "bluez_output.B.1"
    }
    leaked -= {lab.old}
    assert not leaked, leaked
    assert not lab.ended("A") and await lab.level("A") > 15000
    await finish()
    print("ok speaker removal stops only its own playback")

    await lab.sink("L", 2, **{"node.name": "bluez_output_internal.L.1"})
    await lab.daemon(
        "pw-loopback",
        '--capture-props={ node.name=bluez_output.L media.class=Audio/Sink device.id=90002 bluez5.sink-loopback=true filter.smart=true filter.smart.target={ node.name="bluez_output_internal.L.1" } }',
        "--playback-props={ node.name=bluez_playback_internal.L node.passive=true node.dont-fallback=true node.linger=true bluez5.sink-loopback=true }",
    )
    await lab.until(lambda: lab.id("bluez_output.L"))
    await asyncio.sleep(0.5)
    mark = len(lab.seen)
    await lab.play(player, "L", base + "/long")
    route = lab.targets(mark)
    assert route <= {"bluez_output.L", "bluez_output_internal.L.1"}, route
    lab.nodes["L"].kill()
    await lab.until(lambda: lab.ended("L"))
    assert lab.ended("L")[0]["error_code"] == "sink_missing"
    await finish()
    print("ok speaker with a headset loopback, routed through", *route)

    await service(lab, base)
    print("ok service releases the lease after a natural end and a denied source")

    from bluadio.sendspin_audio import PipeWireSendspinOutput

    ss_out = PipeWireSendspinOutput(lambda a: ADAPTER)
    ss_errors = []
    mark = len(lab.seen)
    pcm_chunk = tone(0.1)[44:]
    await ss_out.start(
        "adapter",
        SPEAKERS["A"],
        {"sample_rate": 48000, "channels": 2, "bit_depth": 16},
        valid=lambda: True,
        on_error=ss_errors.append,
    )
    feeding = True

    async def feed_pcm():
        while feeding:
            await ss_out.write_pcm(pcm_chunk)
            await asyncio.sleep(0.05)

    feed_task = asyncio.create_task(feed_pcm())
    try:
        assert ss_out.set_duck(0.2) == 0.2
        await player.play_overlay(
            "A",
            "adapter",
            SPEAKERS["A"],
            {"url": base + "/short", "volume": 1.0, "muted": False},
            lambda: True,
        )
        assert ss_out.set_duck(1.0) == 1.0
        assert ss_out.is_running() and not ss_errors
        assert lab.targets(mark) == {"bluez_output.A.1"}, lab.targets(mark)
    finally:
        feeding = False
        await asyncio.gather(feed_task, return_exceptions=True)
        assert await ss_out.stop()
    await finish()
    print("ok Sendspin local announce mixing and ducking on sink A only")

    await lab.sink("B", 1)
    p = await asyncio.create_subprocess_exec(
        sys.executable,
        __file__,
        "--orphan",
        base + "/long",
        stdout=asyncio.subprocess.PIPE,
    )
    pid = int(await asyncio.wait_for(p.stdout.readline(), 15))
    assert await p.wait() == -signal.SIGKILL
    await lab.until(lambda: not Path(f"/proc/{pid}/cmdline").exists(), 3)
    print("ok service crash leaves no player")


async def main(root):
    async with contextlib.AsyncExitStack() as stack:
        home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        setup(root, home)
        lab = Lab(stack, home)
        bus = await asyncio.create_subprocess_exec(
            "dbus-daemon",
            "--session",
            "--nofork",
            "--print-address",
            stdout=asyncio.subprocess.PIPE,
        )

        async def end():
            bus.kill()
            await bus.wait()

        stack.push_async_callback(end)
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = (
            (await asyncio.wait_for(bus.stdout.readline(), 5)).decode().strip()
        )
        await lab.daemon("pipewire")
        await lab.until((home / "pipewire-0").exists)
        await lab.daemon("wireplumber", "-p", "policy")
        watch = asyncio.create_task(lab.graph.monitor(lab.record))
        try:
            await lab.until(
                lambda: any(
                    "WirePlumber" in p.get("application.name", "")
                    for _, p in lab.graph.props("PipeWire:Interface:Client")
                )
            )
            # Sinks made while WirePlumber still starts are never linkable.
            await asyncio.sleep(1)
            await lab.sink("A", 0, **{"priority.session": 2000})
            await lab.sink("B", 1)
            lab.old = lab.id("bluez_output.B.1")
            await asyncio.sleep(0.5)
            await scenarios(lab)
        except BaseException:
            for log in home.glob("*.log"):
                text = log.read_text(errors="replace")[-1500:]
                print("---", log.name, re.sub(r"\x1b\[[0-9;]*m", "", text))
            print(json.dumps(sorted(map(str, lab.targets()))), lab.ends)
            raise
        finally:
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)
    print("Real MPV and PipeWire playback passed")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--orphan"]:
        asyncio.run(orphan(None, sys.argv[2]))
    else:
        path = Path(next((a for a in sys.argv[1:] if a != "--memory"), "/")).resolve()
        asyncio.run(asyncio.wait_for(main(path), 120))
