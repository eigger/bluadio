import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_proxy import command, lab, register  # noqa: F401

from bluadio import player as players
from bluadio.graph import DEVICE, LINK, NODE, Graph, Sink
from bluadio.ledger import Fault
from bluadio.media import allowed, fetch
from bluadio.player import Playback, Player

ORIGIN = "https://ha.example"
ADDRESS = "12:34:56:78:90:AB"


@pytest.mark.parametrize(
    "url",
    [
        "http://ha.example/a",
        "https://ha.example:8443/a",
        "https://ha.example.evil/a",
        "https://ha.example@evil.example/a",
        "https://user@ha.example/a",
        "https://evil.example\\@ha.example/a",
        "https://ha.example/a\n",
        "file:///etc/passwd",
        "//ha.example/a",
        "https://ha.example:bad/a",
        "",
    ],
)
def test_denied_urls(url):
    with pytest.raises(Fault, match="origin_denied") as caught:
        allowed(url, [ORIGIN])
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


def test_signed_url_is_kept():
    url = ORIGIN + "/api/tts/a.mp3?authSig=a.b-c_d%2Be"
    assert str(allowed(url, [ORIGIN])) == url


async def test_redirect_uses_current_policy():
    hits = []

    async def serve(r):
        hits.append((r.path, r.headers.get("Authorization"), r.headers.get("Cookie")))
        if r.path == "/loop":
            raise web.HTTPFound("/loop")
        if r.path == "/start":
            reply = web.HTTPFound("/audio")
            reply.set_cookie("a", "b")
            raise reply
        return web.Response(body=b"abc", content_type="audio/mpeg")

    app = web.Application()
    app.router.add_get("/{x}", serve)
    async with TestServer(app) as server:
        base = str(server.make_url("/")).rstrip("/")
        got = []

        async def write(chunk):
            got.append(chunk)

        await fetch(base + "/start", lambda: [base], write)
        assert b"".join(got) == b"abc"
        assert hits == [("/start", None, None), ("/audio", None, None)]
        with pytest.raises(Fault, match="playback_failed"):
            await fetch(base + "/loop", lambda: [base], write)
        # Permission withdrawn while the first response was in flight.
        policies = iter([[base], []])
        hits.clear()
        with pytest.raises(Fault, match="origin_denied"):
            await fetch(base + "/start", lambda: next(policies), write)
        assert len(hits) == 1
    with pytest.raises(Fault, match="playback_failed"):
        await fetch(base + "/gone", lambda: [base], write)


def node(i, **props):
    return {
        "id": i,
        "type": NODE,
        "info": {"props": {k.replace("__", "."): v for k, v in props.items()}},
    }


def link(i, a, b):
    return {"id": i, "type": LINK, "info": {"output-node-id": a, "input-node-id": b}}


def speaker(i, device, profile="a2dp-sink"):
    return node(
        i,
        node__name=f"bluez_output.{i}",
        object__serial=i,
        media__class="Audio/Sink",
        device__id=device,
        api__bluez5__address=ADDRESS,
        api__bluez5__profile=profile,
    )


def device(i, adapter):
    path = f"/org/bluez/{adapter}/dev_x"
    return {
        "id": i,
        "type": DEVICE,
        "info": {"props": {"api.bluez5.path": path}},
    }


def test_sink_matches_controller_and_profile():
    g = Graph()
    g.apply([device(1, "hci0"), device(2, "hci1"), speaker(3, 1), speaker(4, 2)])
    assert g.sink("/org/bluez/hci0", ADDRESS).id == 3
    assert g.sink("/org/bluez/hci1", ADDRESS.lower()).id == 4
    assert not g.sink("/org/bluez/hci", ADDRESS)
    assert not g.sink("/org/bluez/hci0", "12:34:56:78:90:AC")
    g.apply([speaker(3, 1, "headset-head-unit"), {"id": 4, "info": None}])
    assert not g.sink("/org/bluez/hci0", ADDRESS)
    assert not g.sink("/org/bluez/hci1", ADDRESS)
    # The same address without a known controller cannot be verified.
    g.apply([speaker(5, 99)])
    assert not g.sink("/org/bluez/hci0", ADDRESS)


def test_link_verification():
    g = Graph()
    g.apply([device(1, "hci0"), speaker(3, 1), node(9, bluadio__playback="t")])
    sink = Sink(3, "bluez_output.3", 3, 1)
    assert g.present(sink) and not g.linked("t", sink) and not g.linked("x", sink)
    g.apply([link(20, 9, 3)])
    assert g.linked("t", sink)
    g.apply([link(21, 9, 8)])
    with pytest.raises(Fault, match="sink_missing"):
        g.linked("t", sink)
    g.apply([{"id": 21, "info": None}, {"id": 20, "info": None}])

    front = {"node__link-group": "g", "bluez5__sink-loopback": True}
    g.apply(
        [
            node(10, device__id=1, **front),
            node(11, **front),
            link(22, 9, 10),
        ]
    )
    assert not g.linked("t", sink)
    g.apply([link(23, 11, 3)])
    assert g.linked("t", sink)
    g.apply([link(24, 11, 8)])
    with pytest.raises(Fault, match="sink_missing"):
        g.linked("t", sink)
    g.apply([node(10, device__id=2, **front), {"id": 24, "info": None}])
    with pytest.raises(Fault, match="sink_missing"):
        g.linked("t", sink)
    # A reused object ID is not the speaker that was verified.
    g.apply([node(3, node__name="bluez_output.3", object__serial=77)])
    assert not g.present(sink)


async def playing(x):
    """Start one playback and keep the backend's report callback."""
    grant = await register(x)
    x.p.acquire(grant, x.controller)
    reports = []

    async def backend(sid, a, address, cmd, args, valid, report):
        reports.append((args, report))
        return {"playback": "playing"} if cmd == "play_url" else {}

    x.radio.command = backend
    body = command(grant)
    x.p.command(grant["speaker_id"], body)
    await x.p.work[grant["lease_id"]]
    return grant, body, reports


async def wait_released(proxy, lease_id):
    async with asyncio.timeout(2):
        while proxy.book.get(lease_id)["status"] != "released":
            await asyncio.sleep(0.005)


async def test_natural_end_releases(lab):  # noqa: F811
    x = await lab()
    grant, _, reports = await playing(x)
    sid = grant["speaker_id"]
    assert reports[0][0] == {
        "url": "https://ha.example/secret-url",
        "volume": 0.5,
        "muted": False,
    }
    assert x.p.speaker(sid)["playback"] == "playing"
    reports[0][1]({"playback": "idle", "ended": True, "error_code": None})
    await wait_released(x.p, grant["lease_id"])
    assert x.p.book.get(grant["lease_id"])["status"] == "released"
    assert x.p.speaker(sid)["error_code"] is None
    seen = len(x.events)
    reports[0][1]({"playback": "playing"})
    assert len(x.events) == seen


async def test_replaced_track_cannot_end_new_one(lab):  # noqa: F811
    x = await lab()
    grant, _, reports = await playing(x)
    sid = grant["speaker_id"]
    x.p.command(sid, command(grant, 2))
    old = reports[0][1]
    old({"playback": "idle", "ended": True, "error_code": "sink_missing"})
    await x.p.work[grant["lease_id"]]
    old({"playback": "idle", "ended": True, "error_code": "sink_missing"})
    await asyncio.sleep(0.01)
    s = x.p.speaker(sid)
    assert (s["playback"], s["command_seq"], s["error_code"]) == ("playing", 2, None)
    assert x.p.book.get(grant["lease_id"])["status"] == "active"


async def test_failure_is_kept_after_release(lab):  # noqa: F811
    x = await lab()
    grant, _, reports = await playing(x)
    x.radio.confirm = False
    reports[0][1]({"playback": "idle", "ended": True, "error_code": "sink_missing"})
    await asyncio.sleep(0.01)
    for _ in range(3):
        x.p.tick(False, False)
        await asyncio.sleep(0.01)
    x.radio.confirm = True
    x.p.tick(False, False)
    await wait_released(x.p, grant["lease_id"])
    s = x.p.speaker(grant["speaker_id"])
    assert (s["error_code"], s["connection"]) == ("sink_missing", "disconnected")
    states = [
        d["status"]
        for k, d in x.events
        if k == "lease.updated" and d["lease_id"] == grant["lease_id"]
    ]
    assert states == ["active", "draining", "released"]


async def test_denied_source_never_connects(lab):  # noqa: F811
    x = await lab()
    grant = await register(x)
    x.radio.connections.clear()
    x.p.acquire(grant, x.controller)
    body = command(grant)
    body["args"] = {"url": "https://evil.example/a", "volume": 1, "muted": False}
    x.p.command(grant["speaker_id"], body)
    await x.p.work[grant["lease_id"]]
    assert x.p.book.request(body["request_id"])["error_code"] == "origin_denied"
    assert not x.radio.connections and not x.radio.plays


@pytest.mark.parametrize(
    "extra",
    [
        {"volume": 1.1},
        {"volume": True},
        {"muted": 0},
        {"retain_finite_source": True},
        {"resume_paused_position": 0},
    ],
)
async def test_invalid_play_arguments(lab, extra):  # noqa: F811
    x = await lab()
    grant = await register(x)
    x.p.acquire(grant, x.controller)
    body = command(grant)
    body["args"].update(extra)
    with pytest.raises(Fault, match="invalid_argument"):
        x.p.command(grant["speaker_id"], body)
    assert not x.p.book.request(body["request_id"])


async def test_early_end_follows_command_result(lab):  # noqa: F811
    x = await lab()
    grant = await register(x)
    x.p.acquire(grant, x.controller)

    async def blip(sid, a, address, cmd, args, valid, report):
        report({"playback": "idle", "ended": True, "error_code": None})
        await asyncio.sleep(0)
        return {"playback": "playing"}

    x.radio.command = blip
    x.events.clear()
    x.p.command(grant["speaker_id"], command(grant))
    await wait_released(x.p, grant["lease_id"])
    states = [
        d["playback"]
        for k, d in x.events
        if k == "speaker.updated" and d["lease_id"] == grant["lease_id"]
    ]
    assert states == ["buffering", "playing", "idle"]
    assert x.p.book.get(grant["lease_id"])["status"] == "released"


class Stuck:
    """A process that ignores SIGKILL until told otherwise."""

    returncode = None

    def __init__(self):
        self.gone = asyncio.Event()
        self.kill = Mock()

    async def wait(self):
        await self.gone.wait()
        self.returncode = -9


def backend(monkeypatch, play):
    monkeypatch.setattr(players, "EXIT", 0.05)
    monkeypatch.setattr(Playback, "play", play)
    player = Player(lambda a: "/org/bluez/hci0", lambda: [])
    reports = []

    async def send(cmd, **args):
        return await player.command(
            "s", "a", ADDRESS, cmd, args, lambda: True, reports.append
        )

    return player, reports, send


async def test_unreaped_process_is_never_confirmed(monkeypatch):
    process = Stuck()
    over = asyncio.Event()

    async def play(self):
        self.process = process
        self.start()
        await over.wait()

    player, reports, send = backend(monkeypatch, play)
    await send("play_url", url="", volume=1, muted=False)
    over.set()
    async with asyncio.timeout(1):
        while not process.kill.called:
            await asyncio.sleep(0)
    for _ in range(2):
        with pytest.raises(TimeoutError):
            await player.stop("s")
        assert "s" in player.active
    with pytest.raises(TimeoutError):
        await send("play_url", url="", volume=1, muted=False)
    process.gone.set()
    await player.stop("s")
    assert not player.active and process.returncode == -9 and not reports


async def test_commands_around_the_end_do_not_fail(monkeypatch):
    async def play(self):
        self.writer = Mock()
        self.start()
        await asyncio.Event().wait()

    player, _, send = backend(monkeypatch, play)
    await send("play_url", url="", volume=1, muted=False)
    playback = player.active["s"]
    inflight = asyncio.create_task(send("volume_set", volume=0.3))
    await asyncio.sleep(0)
    assert playback.replies
    playback.finish()
    assert await asyncio.wait_for(inflight, 0.5) == {"volume": 0.3}
    playback.writer.write.reset_mock()
    assert await send("volume_set", volume=0.2) == {"volume": 0.2}
    assert await send("mute_set", muted=True) == {"muted": True}
    assert await send("pause") == {} and await send("resume") == {}
    assert not playback.writer.write.called
    await player.stop("s")


async def test_overlapping_stop_keeps_newer_playback():
    player = Player(lambda a: "", lambda: [])
    newer = Mock()

    async def close():
        player.active["s"] = newer

    player.active["s"] = Mock(close=AsyncMock(side_effect=close))
    await player.stop("s")
    assert player.active["s"] is newer


async def test_overdue_connect_settling_after_release(lab):  # noqa: F811
    x = await lab()
    grant = await register(x)
    x.p.acquire(grant, x.controller)
    started = asyncio.Event()
    settle = asyncio.Event()

    async def connect(a, address, valid):
        started.set()
        while not settle.is_set():
            try:
                await settle.wait()
            except asyncio.CancelledError:
                pass
        raise TimeoutError

    x.radio.connect = connect
    body = command(grant)
    lid = grant["lease_id"]
    x.p.command(grant["speaker_id"], body)
    await asyncio.wait_for(started.wait(), 1)
    # Expire the connect without expiring the lease.
    x.clock[0] = 14
    x.p.book.renew(lid, grant)
    x.clock[0] = 20
    x.p.tick(False, False)
    assert x.p.book.get(lid)["status"] == "draining"
    settle.set()
    await x.p.wait_release(lid)
    assert x.p.book.request(body["request_id"])["error_code"] == "timeout"
    assert x.p.speaker(grant["speaker_id"])["error_code"] == "timeout"


async def test_progress_is_read_when_asked(lab):  # noqa: F811
    x = await lab()
    x.radio.progress = lambda sid: {"position": 12.5, "duration": 180.0}
    grant, _, reports = await playing(x)
    sid = grant["speaker_id"]
    s = x.p.state()["speakers"][0]
    assert (s["position"], s["duration"]) == (12.5, 180.0)
    reports[0][1]({"playback": "idle", "ended": True, "error_code": None})
    await wait_released(x.p, grant["lease_id"])
    s = x.p.speaker(sid)
    assert (s["position"], s["duration"]) == (None, None)


async def test_player_progress(monkeypatch):
    async def play(self):
        self.start()
        await asyncio.Event().wait()

    player, reports, send = backend(monkeypatch, play)
    assert player.progress("s") == {}
    await send("play_url", url="", volume=1, muted=False)
    playback = player.active["s"]
    assert player.progress("s") == {
        "position": None,
        "duration": None,
        "seekable": None,
        "playback_metrics": {"buffer_ms": None, "cache_pauses": 0},
    }
    reader = asyncio.StreamReader()
    events = asyncio.create_task(playback.events(reader))

    async def change(name, data):
        event = {"event": "property-change", "name": name, "data": data}
        reader.feed_data(json.dumps(event).encode() + b"\n")
        await asyncio.sleep(0.01)
        return player.progress("s")

    # A moving position is no event. A stated duration is, once.
    assert await change("time-pos", -0.01) == {
        "position": 0,
        "duration": None,
        "seekable": None,
        "playback_metrics": {"buffer_ms": None, "cache_pauses": 0},
    }
    assert not reports
    assert (await change("duration", 8.0457))["duration"] == 8.046
    assert len(reports) == 1
    # A growing one only tells how much has been read, until the end is reached.
    assert (await change("duration", 20.5))["duration"] is None
    await change("demuxer-cache-state", {"eof": False})
    assert (await change("duration", 180.0))["duration"] is None
    assert len(reports) == 2
    assert (await change("demuxer-cache-state", {"eof": True}))["duration"] == 180
    assert len(reports) == 3
    for end in (10, 20):
        await change(
            "demuxer-cache-state", {"seekable-ranges": [{"start": 0, "end": end}]}
        )
        assert len(reports) == 4
    await change("demuxer-cache-state", {})
    assert len(reports) == 5
    await change("demuxer-cache-state", {"cache-duration": 0.725})
    await change("paused-for-cache", True)
    await change("paused-for-cache", True)
    assert (await change("paused-for-cache", False))["playback_metrics"] == {
        "buffer_ms": 725,
        "cache_pauses": 1,
    }
    events.cancel()
    playback.finish()
    assert player.progress("s") == {}
    await player.stop("s")


async def test_seek_stays_in_the_received_part(monkeypatch):
    async def play(self):
        self.writer = Mock()
        self.start()
        await asyncio.Event().wait()

    player, _, send = backend(monkeypatch, play)
    await send("play_url", url="", volume=1, muted=False)
    playback = player.active["s"]
    playback.values["time-pos"] = 50
    playback.received([{"start": 0, "end": 5}, {"start": 40, "end": 90}])
    assert player.progress("s")["seekable"] == [40, 90]
    # MPV would report success and stay where it is.
    for position in (39, 91):
        with pytest.raises(Fault, match="seek_range"):
            await send("seek", position=position)
    assert not playback.writer.write.called

    def answer(error):
        (reply,) = playback.replies.values()
        reply.set_result({"error": error})

    task = asyncio.create_task(send("seek", position=60))
    await asyncio.sleep(0)
    answer("success")
    await asyncio.sleep(0.01)
    assert not task.done()
    playback.restarted.set()
    assert (await task)["playback"] == "paused"
    assert player.progress("s")["position"] == 60
    # A refused seek leaves the playback alone.
    task = asyncio.create_task(send("seek", position=70))
    await asyncio.sleep(0)
    answer("error running command")
    with pytest.raises(Fault, match="seek_failed"):
        await task
    playback.call = AsyncMock(side_effect=TimeoutError)
    with pytest.raises(Fault, match="seek_failed"):
        await send("seek", position=70)
    assert player.progress("s")["position"] == 60 and not playback.ended
    await player.stop("s")


@pytest.mark.parametrize("position", [-1, None, True, "5"])
async def test_invalid_seek(lab, position):  # noqa: F811
    x = await lab()
    grant, _, _ = await playing(x)
    body = dict(command(grant, 2, "seek"), args={"position": position})
    with pytest.raises(Fault, match="invalid_argument"):
        x.p.command(grant["speaker_id"], body)
    assert x.p.book.get(grant["lease_id"])["status"] == "active"


@pytest.mark.parametrize("code", ["seek_failed", "seek_range"])
async def test_seek_failure_preserves_lease(lab, code):  # noqa: F811
    x = await lab()
    grant, _, _ = await playing(x)
    lid, sid = grant["lease_id"], grant["speaker_id"]
    x.radio.command = AsyncMock(side_effect=Fault(code))
    body = dict(command(grant, 2, "seek"), args={"position": 5})
    x.p.command(sid, body)
    await x.p.work[lid]
    result = x.p.book.request(body["request_id"])
    assert result["status"] == "failed" and result["error_code"] == code
    assert x.p.book.get(lid)["status"] == "active"
    assert x.p.speaker(sid)["playback"] == "playing"
    assert x.p.speaker(sid)["command_seq"] == 2
    x.p.command(sid, body)
    x.radio.command.assert_awaited_once()


async def test_hold_only_on_clean_end(lab):  # noqa: F811
    x = await lab()
    grant, _, reports = await playing(x)
    sid, lid = grant["speaker_id"], grant["lease_id"]
    body = command(grant, 2)
    body["args"]["hold_at_end"] = True
    x.p.command(sid, body)
    await x.p.work[lid]
    reports[-1][1]({"ended": True, "error_code": None})
    await asyncio.gather(*x.p.endings)
    assert x.p.speaker(sid)["completed_request_id"] == body["request_id"]
    assert x.p.book.valid(lid)
    next_track = command(grant, 3)
    next_track["args"]["hold_at_end"] = True
    x.p.command(sid, next_track)
    await x.p.work[lid]
    assert "completed_request_id" not in x.p.speaker(sid)
    reports[-1][1]({"ended": True, "error_code": "sink_missing"})
    await wait_released(x.p, lid)


@pytest.mark.parametrize("paused", [True, False])
async def test_announce_preserves_decoder(monkeypatch, paused):
    async def play(self):
        self.values["pause"] = paused
        self.start()
        if self.args["url"] == "music":
            await asyncio.Event().wait()

    player, _, send = backend(monkeypatch, play)
    await send("play_url", volume=0.25, muted=False, url="music")
    original = player.active["s"]
    original.call = AsyncMock()
    await send("announce", url="speech")
    assert player.active["s"] is original and not player.overlays
    assert original.call.await_count == (0 if paused else 2)
    await send("sound_mode", sound_mode="Voice")
    original.call.assert_awaited_with("af", "set", players.FILTERS["Voice"])
    await player.stop("s")


async def test_announcement_failure_restores_music(monkeypatch):
    async def play(self):
        if self.args["url"] == "broken":
            raise Fault("unsupported_media")
        self.values["pause"] = False
        self.start()
        await asyncio.Event().wait()

    player, _, send = backend(monkeypatch, play)
    await send("play_url", volume=0.25, muted=False, url="music")
    original = player.active["s"]
    original.call = AsyncMock()
    with pytest.raises(Fault, match="unsupported_media"):
        await send("announce", url="broken")
    original.call.assert_awaited_with("set_property", "pause", False)
    assert player.active["s"] is original and not player.overlays
    await player.stop("s")


async def test_mute_interrupts_speech(lab):  # noqa: F811
    x = await lab()
    grant, _, _ = await playing(x)
    sid, lid = grant["speaker_id"], grant["lease_id"]
    started = asyncio.Event()

    async def backend(sid, a, address, cmd, args, valid, report):
        if cmd == "announce":
            started.set()
            await asyncio.Event().wait()
        return {"muted": True}

    x.radio.command = backend
    speech = command(grant, 2, "announce")
    speech["args"] = {"url": "https://ha.example/speech"}
    x.p.command(sid, speech)
    await asyncio.wait_for(started.wait(), 1)
    mute = command(grant, 3, "mute_set")
    mute["args"] = {"muted": True}
    x.p.command(sid, mute)
    await asyncio.wait_for(x.p.work[lid], 1)
    assert x.p.speaker(sid)["muted"] and x.p.book.valid(lid)
    assert x.p.book.request(speech["request_id"])["status"] == "cancelled"
    x.p.release(grant)
    await wait_released(x.p, lid)


@pytest.mark.parametrize(
    ("profile", "kind"),
    [
        ("usb-test.analog-stereo", "USB DAC"),
        ("platform.analog-stereo", "AUX"),
        ("pci.hdmi-stereo", "HDMI"),
    ],
)
def test_hardware_sink_identity(profile, kind):
    g = Graph()
    device = node(1, device__api="alsa", device__name="alsa_card.test")
    device["type"] = DEVICE

    def output(i):
        return node(
            i,
            media__class="Audio/Sink",
            device__id=1,
            node__name="alsa_output." + profile,
            object__serial=i,
        )

    g.apply([device, output(2), speaker(4, 1)])
    (key,) = g.outputs()
    assert g.outputs()[key][0] == kind
    target = g.sink(key, key)
    assert target.id == 2
    g.apply([output(3)])
    assert not g.sink(key, key)
    g.apply([{"id": 2, "info": None}])
    assert not g.present(target)
    assert g.sink(key, key).id == 3
    device["info"]["props"]["device.name"] = "other"
    assert not g.sink(key, key)


@pytest.mark.parametrize(
    "outcome", ["success", "failure", "cancel", "paused", "nested"]
)
async def test_duck_volume_is_temporary(monkeypatch, outcome):
    started = asyncio.Event()

    async def play(self):
        self.values["pause"] = outcome == "paused"
        if self.args["url"] == "speech":
            assert self.args["volume"] == 0.8 and self.args["muted"]
            assert self.preference == "auto"
            started.set()
            if outcome == "failure":
                raise Fault("unsupported_media")
        self.start()
        if self.args["url"] == "music" or outcome == "cancel":
            await asyncio.Event().wait()

    player, _, send = backend(monkeypatch, play)
    opts = {"announcement_volume": 0.1} if outcome == "nested" else {}
    await send(
        "play_url",
        volume=0.6,
        muted=True,
        url="music",
        output_preference="quality",
        **opts,
    )
    original = player.active["s"]
    original.call = AsyncMock()
    task = asyncio.create_task(
        send(
            "announce",
            url="speech",
            mode="duck",
            duck_ratio=0.2,
            fade_ms=0,
            announcement_volume=0.8,
        )
    )
    await asyncio.wait_for(started.wait(), 1)
    if outcome == "cancel":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    elif outcome == "failure":
        with pytest.raises(Fault, match="unsupported_media"):
            await task
    else:
        await task
    assert not player.overlays and original.snapshot()["volume"] == 0.6
    assert original.temporary_volume == (outcome == "nested")
    if outcome == "paused":
        original.call.assert_not_awaited()
    elif outcome == "nested":
        original.call.assert_awaited_with("set_property", "pause", False)
    else:
        assert [call.args for call in original.call.await_args_list] == [
            ("set_property", "volume", 12),
            ("set_property", "volume", 60),
        ]
    await player.stop("s")


async def test_announcement_validation(lab):  # noqa: F811
    x = await lab()
    grant, _, _ = await playing(x)
    sid = grant["speaker_id"]
    assert x.p.speaker(sid)["announcement_options"] == 1
    for invalid in (
        {"mode": "mix"},
        {"duck_ratio": True},
        {"fade_ms": 2001},
        {"announcement_volume": -1},
    ):
        speech = command(grant, 2, "announce")
        speech["args"] = {"url": "https://ha.example/speech", **invalid}
        with pytest.raises(Fault):
            x.p.command(sid, speech)
    x.p.release(grant)
    await wait_released(x.p, grant["lease_id"])
