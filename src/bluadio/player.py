"""One MPV process per playback, silent until its output link is verified."""

import asyncio
import json
import math
import shutil
import socket
import sys
from collections.abc import Callable
from uuid import uuid4

from .graph import Graph, Sink
from .host import environment
from .ledger import Fault, require
from .media import fetch
from .quality import FORMATS as PCM_FORMATS
from .quality import (
    PCM24,
    RATES,
    details,
    idle,
    node_format,
    profile,
    restore_format,
    select_profile,
    set_format,
    supported,
)

# Cut competing frequencies instead of boosting output beyond the chosen level.
FILTERS = {
    "Flat": "",
    "Voice": "lavfi=[highpass=f=180,lowpass=f=5000]",
    "Bass": "lavfi=[treble=g=-5:f=350]",
}

FORMATS = "mp3,wav,w64,aiff,ogg,flac,aac,mov,mp4,m4a,matroska,webm"
OBSERVED = (
    "pause",
    "core-idle",
    "paused-for-cache",
    "volume",
    "mute",
    "time-pos",
    "duration",
    "demuxer-cache-state",
)
Report = Callable[[dict], None]
EXIT = 5.0
START = 20.0  # A first start from an SD card can take several seconds.


def arguments(
    fd: int, sink: str, volume: float, muted: bool, rate: str = "auto"
) -> list[str]:
    rate, _, pcm = rate.partition("/")
    return [
        "mpv",
        "--no-config",
        "--idle=yes",
        "--no-terminal",
        "--vid=no",
        "--sid=no",
        "--force-window=no",
        "--load-scripts=no",
        "--osc=no",
        "--ytdl=no",
        "--input-default-bindings=no",
        "--input-media-keys=no",
        "--resume-playback=no",
        # Content cannot name another file, stream or playlist entry to open.
        "--load-unsafe-playlists=no",
        "--autoload-files=no",
        "--access-references=no",
        "--ordered-chapters=no",
        "--demuxer=lavf",
        f"--demuxer-lavf-o=format_whitelist=[{FORMATS}]",
        "--cache=yes",
        # Most tracks fit, so their duration is soon known. See Playback.known.
        "--demuxer-max-bytes=32MiB",
        # Played parts are kept, because a pipe cannot be read again to seek back.
        "--demuxer-max-back-bytes=32MiB",
        "--ao=pipewire",
        *(
            [f"--audio-format={PCM_FORMATS[pcm]}"]
            if rate in RATES and pcm in PCM_FORMATS
            else []
        ),
        *([f"--audio-samplerate={rate}"] if rate in RATES else []),
        f"--audio-device=pipewire/{sink}",
        "--audio-fallback-to-null=no",
        "--volume-max=100",
        f"--volume={volume * 100:.4f}",
        f"--mute={'yes' if muted else 'no'}",
        "--pause=yes",
        f"--input-ipc-client=fd://{fd}",
    ]


def protected(token: str) -> dict[str, str]:
    env = environment()
    for name in ("PIPEWIRE_NODE", "PIPEWIRE_AUTOCONNECT", "PIPEWIRE_ALSA"):
        env.pop(name, None)
    # Linger waits out a target that is briefly unlinkable. Without it the session
    # manager destroys the stream. Our own time limit still ends the wait.
    env["PIPEWIRE_PROPS"] = (
        "{ node.dont-fallback=true node.linger=true "
        "node.dont-reconnect=true node.dont-move=true node.follow-default-target=false state.restore-props=false"
        f' state.restore-target=false bluadio.playback="{token}" }}'
    )
    return env


FINITE_SOURCE_LIMIT = 8 * 1024 * 1024


class Playback:
    def __init__(
        self,
        adapter: str,
        address: str,
        args: dict,
        origins: Callable[[], list[str]],
        valid: Callable[[], bool],
        report: Report,
    ):
        self.adapter = adapter
        self.address = address
        self.args = args
        self.origins = origins
        self.valid = valid
        self.report = report
        self.token = str(uuid4())
        self.graph = Graph()
        self.preference = args.get("output_preference", "auto")
        self.fallback: str | None = None
        self.wired_request = "auto"
        self.restore_pcm: str | None = None
        self.restoring: asyncio.Task | None = None
        self.switching = False
        self.changed = asyncio.Event()
        self.sink: Sink | None = None
        self.process: asyncio.subprocess.Process | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.replies: dict[int, asyncio.Future] = {}
        self.sequence = 0
        self.stage = "starting the player"
        self.position_revision = 0
        self.observed_position: float | None = None
        self.values: dict = {
            "pause": True,
            "paused-for-cache": False,
            "volume": args["volume"] * 100,
            "mute": args["muted"],
        }
        self.temporary_volume = "announcement_volume" in args
        self.sent: dict = {}
        self.lengths = 0
        self.complete = False
        self.announced = False
        self.reported_seekable = False
        self.seekable: list[float] | None = None
        self.found = asyncio.Event()
        self.linked = asyncio.Event()
        self.unlinked = asyncio.Event()
        self.loaded = asyncio.Event()
        self.moving = asyncio.Event()
        self.restarted = asyncio.Event()
        self.ended = False
        self.closed = False
        self.finite_source: bytearray | None = (
            bytearray() if args.get("retain_finite_source") is True else None
        )
        self.finite_source_complete = False
        self.cache_pauses = 0
        self.buffer_ms: int | None = None
        self.ready: asyncio.Future = asyncio.get_running_loop().create_future()
        self.task = asyncio.create_task(self.run())

    def snapshot(self) -> dict:
        v = self.values
        return {
            "playback": "paused"
            if v["pause"]
            else "buffering"
            if v["paused-for-cache"]
            else "playing",
            "volume": round(v["volume"] / 100, 4),
            "muted": v["mute"],
        }

    @property
    def known(self) -> bool:
        """MP3, WAV and others are only as long as what MPV has read so far.

        That length keeps changing. A stated one is set once.
        """
        return self.complete or self.lengths == 1

    def progress(self) -> dict:
        """Seconds. The position moves without reports, so read it when needed."""
        if self.ended:
            return {}
        position, duration = (self.values.get(k) for k in ("time-pos", "duration"))
        return {
            **(
                {
                    "output_audio": {
                        "requested": self.preference,
                        "fallback": self.fallback,
                        **details(self.graph, self.sink),
                    }
                }
                if self.sink
                else {}
            ),
            "position": None if position is None else round(max(position, 0), 3),
            "duration": round(duration, 3)
            if self.known and duration and duration > 0
            else None,
            "seekable": self.seekable,
            "playback_metrics": {
                "buffer_ms": self.buffer_ms,
                "cache_pauses": self.cache_pauses,
            },
        }

    async def seek(self, position: float) -> None:
        """Only acknowledge a move after MPV restarts the current track."""
        start, end = self.seekable or (0, -1)
        require(start <= position <= end, "seek_range")
        self.restarted.clear()
        try:
            await self.call("seek", position, "absolute+exact")
            async with asyncio.timeout(3):
                await self.restarted.wait()
        except (Fault, TimeoutError) as exc:
            raise Fault("seek_failed") from exc
        require(not self.ended, "seek_failed")
        self.values["time-pos"] = position

    def inspect(self) -> None:
        """Called for every graph change, before any later change is read."""
        if self.switching:
            self.changed.set()
            return
        if not self.sink:
            self.sink = self.graph.sink(self.adapter, self.address)
            if self.sink:
                self.found.set()
            return
        require(self.graph.present(self.sink), "sink_missing")
        if self.adapter.startswith("pw-"):
            require(
                self.graph.sink(self.adapter, self.address) == self.sink, "sink_missing"
            )
        if self.ended:
            return
        if self.graph.linked(self.token, self.sink):
            self.linked.set()
            self.unlinked.clear()
        elif self.linked.is_set():
            self.unlinked.set()

    def finish(self) -> None:
        """The track is over. Its own report follows, so late commands are moot."""
        self.ended = True
        self.restarted.set()
        for reply in self.replies.values():
            if not reply.done():
                reply.set_result({"error": "success"})

    async def call(self, *command: object, limit: float = 3) -> object | None:
        if self.ended:
            return None
        require(self.writer, "playback_failed")
        assert self.writer
        self.sequence += 1
        rid = self.sequence
        reply = self.replies[rid] = asyncio.get_running_loop().create_future()
        try:
            self.writer.write(
                json.dumps({"command": command, "request_id": rid}).encode() + b"\n"
            )
            async with asyncio.timeout(limit):
                response = await reply
                require(response.get("error") == "success", "playback_failed")
                return response.get("data")
        except ConnectionError:
            raise Fault("playback_failed") from None
        finally:
            self.replies.pop(rid, None)

    async def events(self, reader: asyncio.StreamReader) -> None:
        while line := await reader.readline():
            message = json.loads(line)
            if "error" in message:
                reply = self.replies.get(message.get("request_id"))
                if reply and not reply.done():
                    reply.set_result(message)
                continue
            event = message.get("event")
            if event == "file-loaded":
                self.loaded.set()
            elif event == "playback-restart":
                self.restarted.set()
            elif event == "property-change" and message.get("data") is not None:
                name, data = message["name"], message["data"]
                if name == "volume" and self.temporary_volume:
                    continue  # Keep the user level in snapshots during announcements.
                if name == "demuxer-cache-state":
                    seconds = data.get("cache-duration")
                    self.buffer_ms = (
                        round(seconds * 1000)
                        if type(seconds) in (float, int) and 0 <= seconds < 1e12
                        else None
                    )
                    self.complete = self.complete or bool(data.get("eof"))
                    self.received(data.get("seekable-ranges") or [])
                else:
                    if name == "paused-for-cache" and data and not self.values[name]:
                        self.cache_pauses += 1
                    self.values[name] = data
                    if name == "time-pos":
                        self.position_revision += 1
                        self.observed_position = (
                            float(data) if type(data) in (int, float) else None
                        )
                if name == "duration":
                    self.lengths += 1
                if name == "core-idle" and not data:
                    self.moving.set()
                self.publish()
            elif event == "end-file":
                self.finish()
                if message.get("reason") == "eof":
                    return
                raise Fault(
                    "playback_failed" if self.loaded.is_set() else "unsupported_media"
                )
        raise Fault("playback_failed")

    def received(self, ranges: list[dict]) -> None:
        """Keep the part around the current position."""
        now = self.values.get("time-pos") or 0
        self.seekable = next(
            (
                [round(max(r["start"], 0), 3), round(r["end"], 3)]
                for r in ranges
                if r["start"] - 1 <= now <= r["end"] + 1
            ),
            None,
        )

    def publish(self) -> None:
        current = self.snapshot()
        changed = (
            current != self.sent
            or self.known != self.announced
            or bool(self.seekable) != self.reported_seekable
        )
        if self.ready.done() and not self.closed and changed:
            self.sent = current
            self.announced = self.known
            self.reported_seekable = bool(self.seekable)
            self.report(current)

    async def feed(self) -> None:
        assert self.process and self.process.stdin
        pipe = self.process.stdin

        async def write(chunk: bytes) -> None:
            if self.finite_source is not None:
                if len(self.finite_source) + len(chunk) <= FINITE_SOURCE_LIMIT:
                    self.finite_source.extend(chunk)
                else:
                    self.finite_source = None
            try:
                pipe.write(chunk)
                await pipe.drain()
            except (BrokenPipeError, ConnectionResetError):
                # MPV closed its input. Its own event carries the reason.
                await asyncio.Event().wait()

        # Only a local command can pass a function. API arguments are JSON.
        if callable(feed := self.args.get("feed")):
            await feed(write)
        else:
            await fetch(self.args["url"], self.origins, write)
        self.finite_source_complete = self.finite_source is not None
        pipe.close()

    async def conduct(self) -> None:
        for name in OBSERVED:
            await self.call("observe_property", 1, name, limit=START)
        mode = self.args.get("sound_mode", "Flat")
        if mode != "Flat":
            await self.call("af", "set", FILTERS[mode])
        self.stage = "opening the audio"
        await self.call("loadfile", "fd://0")
        async with asyncio.timeout(25):
            await self.loaded.wait()
        try:
            async with asyncio.timeout(5):
                await self.linked.wait()
        except TimeoutError:
            raise Fault("sink_missing") from None
        require(self.valid(), "lease_expired")
        resume_position = self.args.get("resume_paused_position")
        if resume_position is not None:
            async with asyncio.timeout(10):
                while (
                    not self.seekable
                    or not self.seekable[0] <= resume_position <= self.seekable[1]
                ):
                    require(self.valid() and not self.ended, "playback_failed")
                    await asyncio.sleep(0.05)
            revision = self.position_revision
            await self.seek(resume_position)
            async with asyncio.timeout(3):
                while self.position_revision <= revision:
                    require(self.valid() and not self.ended, "playback_failed")
                    await asyncio.sleep(0.05)
            observed = self.observed_position
            require(
                observed is not None
                and math.isfinite(observed)
                and abs(observed - resume_position) <= 0.1,
                "seek_failed",
            )
            require(
                self.valid()
                and self.values.get("pause") is True
                and self.sink is not None
                and self.graph.present(self.sink)
                and self.graph.linked(self.token, self.sink)
                and not self.unlinked.is_set(),
                "playback_failed",
            )
            self.start()
            while True:
                await self.unlinked.wait()
                await asyncio.sleep(1)
                require(not self.unlinked.is_set() or self.ended, "sink_missing")
        self.stage = "sending sound to the speaker"
        await self.call("set_property", "pause", False)
        async with asyncio.timeout(10):
            await self.moving.wait()
        await self.restore_output()
        self.start()
        while True:
            await self.unlinked.wait()
            # Normal completion also unlinks, just before its end-file event.
            await asyncio.sleep(1)
            require(not self.unlinked.is_set() or self.ended, "sink_missing")

    def start(self) -> None:
        if not self.ready.done():
            self.sent = self.snapshot()
            self.announced = self.known
            self.reported_seekable = bool(self.seekable)
            self.ready.set_result(self.sent)

    async def restore_output(self) -> None:
        if self.restore_pcm and self.sink:
            if self.restoring is None:
                self.restoring = asyncio.create_task(
                    self._restore(self.sink, self.restore_pcm)
                )
            await asyncio.shield(self.restoring)

    async def _restore(self, sink: Sink, fmt: str) -> None:
        try:
            async with asyncio.timeout(3):
                await restore_format(self.adapter, sink, fmt)
        except Exception:
            self.fallback = "restore_failed"
            print(
                "Cannot restore ALSA format. Stop playback and restart PipeWire if the format remains fixed.",
                file=sys.stderr,
                flush=True,
            )

    async def configure_output(self, monitor: asyncio.Task) -> None:
        if self.preference == "auto":
            return
        assert self.sink
        wired = self.adapter.startswith("pw-")
        if self.preference not in supported(self.graph, self.sink, wired):
            self.fallback = "not_advertised"
            return
        if wired:
            fmt = self.preference.partition("/")[2]
            if (
                fmt in PCM24
                and details(self.graph, self.sink).get("format") != fmt
                and node_format(self.graph, self.sink) != fmt
            ):
                if not idle(self.graph, self.sink):
                    self.fallback = "output_busy"
                    return
                self.restore_pcm = fmt
                if not await set_format(self.sink, fmt):
                    self.fallback = "format_failed"
                    await self.restore_output()
                    return
            self.wired_request = self.preference
            return
        target = profile(self.graph, self.sink, self.preference)
        if not target:
            return
        self.switching = True
        try:
            if not await select_profile(*target):
                self.fallback = "profile_failed"
                return
            async with asyncio.timeout(5):
                while True:
                    if monitor.done():
                        monitor.result()
                    self.changed.clear()
                    sink = self.graph.sink(self.adapter, self.address)
                    if (
                        sink
                        and isinstance(sink.device, int)
                        and sink.device == self.sink.device
                    ):
                        params = (
                            self.graph.objects[sink.device]["info"].get("params") or {}
                        )
                        if any(
                            p.get("index") == target[1]
                            for p in params.get("Profile") or []
                        ):
                            if (
                                sink != self.sink
                                or self.preference == "quality"
                                or self.preference
                                == details(self.graph, sink).get("codec")
                            ):
                                self.sink = sink
                                return
                    await self.changed.wait()
        except TimeoutError:
            raise Fault("sink_missing") from None
        finally:
            self.switching = False

    async def play(self) -> None:
        monitor = asyncio.create_task(self.graph.monitor(self.inspect))
        tasks: set[asyncio.Task] = {monitor}
        try:
            found = asyncio.create_task(self.found.wait())
            tasks.add(found)
            await asyncio.wait(tasks, timeout=10, return_when=asyncio.FIRST_COMPLETED)
            if monitor.done():
                monitor.result()
            require(self.sink, "sink_missing")
            assert self.sink
            require(self.valid(), "lease_expired")
            await self.configure_output(monitor)
            require(self.valid(), "lease_expired")
            require(
                self.graph.sink(self.adapter, self.address) == self.sink, "sink_missing"
            )
            reader = await self.spawn(self.sink.name)
            events = asyncio.create_task(self.events(reader))
            tasks = {
                monitor,
                events,
                asyncio.create_task(self.feed()),
                asyncio.create_task(self.conduct()),
            }
            pending = tasks
            while True:
                done, pending = await asyncio.wait(
                    pending, return_when=asyncio.FIRST_COMPLETED
                )
                if monitor in done:
                    monitor.result()
                failed = next((t for t in done if t.exception()), None)
                if failed or events in done:
                    # A removed sink can end MPV with exit code 0. Let the graph
                    # report it first, and let the radio play its last buffer.
                    await asyncio.wait({monitor}, timeout=0.5)
                    if monitor.done():
                        monitor.result()
                    if failed:
                        failed.result()
                    return
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def spawn(self, sink: str) -> asyncio.StreamReader:
        ours, theirs = socket.socketpair()
        try:
            with theirs:
                # MPV quits when this private connection closes, even after a crash.
                self.process = await asyncio.create_subprocess_exec(
                    *arguments(
                        theirs.fileno(),
                        sink,
                        self.args.get("announcement_volume", self.args["volume"]),
                        self.args["muted"],
                        self.wired_request
                        if self.adapter.startswith("pw-")
                        else "auto",
                    ),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                    pass_fds=[theirs.fileno()],
                    env=protected(self.token),
                    cwd="/",
                )
            reader, self.writer = await asyncio.open_connection(sock=ours)
        except BaseException:
            ours.close()
            raise
        return reader

    async def kill(self) -> None:
        if self.writer:
            self.writer.close()
        if self.process:
            if self.process.returncode is None:
                self.process.kill()
            await self.process.wait()

    async def run(self) -> None:
        code = None
        try:
            await self.play()
        except Fault as exc:
            code = exc.code
        except TimeoutError:
            code = "timeout"
            print(f"Playback timed out while {self.stage}", flush=True)
        except Exception:
            code = "playback_failed"
        finally:
            self.finish()
            try:
                await self.kill()
            finally:
                await self.restore_output()
            if self.closed:
                self.ready.cancel()
        if self.closed:
            return
        if not self.ready.done():
            if code:
                self.ready.set_exception(Fault(code))
                return
            # Shorter than one observation interval, but played to its end.
            self.values["pause"] = False
            self.start()
        self.report({"playback": "idle", "ended": True, "error_code": code})

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.task.cancel()
        await asyncio.wait({self.task}, timeout=EXIT)
        if not self.task.done():
            raise TimeoutError
        self.ready.cancel()
        # Cancelling may have interrupted the task's own wait for the process.
        async with asyncio.timeout(EXIT):
            await self.kill()
            await self.restore_output()


class Player:
    """Audio backend. Only outputs whose routing can be verified may sound."""

    def __init__(
        self,
        locate: Callable[[str], str | None],
        origins: Callable[[], list[str]],
    ):
        self.locate = locate
        self.origins = origins
        self.active: dict[str, Playback] = {}
        self.interrupted: set[str] = set()
        self.overlays: dict[str, Playback] = {}
        self.sendspin_overlays: dict[str, Playback] = {}
        self.suspended_finite: dict[str, tuple[bytes, dict, float]] = {}

    async def suspend_finite(self, sid: str, valid: Callable[[], bool]) -> float:
        """Close only a paused, fully buffered track with a verified position."""
        playback = self.active.get(sid)
        require(playback is not None and sid not in self.overlays, "playback_failed")
        assert playback
        paused = await playback.call("get_property", "pause")
        position = await playback.call("get_property", "time-pos")
        seekable = playback.seekable
        if type(position) not in (int, float):
            raise Fault("playback_failed")
        assert isinstance(position, (int, float))
        require(
            valid()
            and not playback.ended
            and paused is True
            and playback.values.get("pause") is True
            and self.active.get(sid) is playback
            and playback.finite_source_complete
            and playback.finite_source is not None
            and bool(playback.finite_source)
            and math.isfinite(position)
            and seekable is not None
            and seekable[0] <= position <= seekable[1],
            "playback_failed",
        )
        assert playback.finite_source is not None
        source = bytes(playback.finite_source)
        args = dict(playback.args)
        args.pop("feed", None)
        args.update(
            volume=playback.values["volume"] / 100, muted=playback.values["mute"]
        )
        await playback.close()
        current = self.active.get(sid) is playback
        if current:
            self.active.pop(sid)
        require(valid() and current, "playback_failed")
        self.suspended_finite[sid] = (source, args, position)
        return position

    async def restore_finite(
        self,
        sid: str,
        adapter: str,
        address: str,
        valid: Callable[[], bool],
        report: Report,
    ) -> dict:
        """Consume a retained source once and restore it paused on the chosen sink."""
        require(
            valid() and sid not in self.active and sid in self.suspended_finite,
            "playback_failed",
        )
        source, args, position = self.suspended_finite.pop(sid)

        async def feed(write):
            nonlocal source
            try:
                for offset in range(0, len(source), 65536):
                    require(valid(), "lease_expired")
                    await write(source[offset : offset + 65536])
            finally:
                source = b""

        path = adapter if adapter.startswith("pw-") else self.locate(adapter)
        require(path and valid(), "sink_missing")
        assert path
        current = self.active[sid] = Playback(
            path,
            address,
            {
                **args,
                "feed": feed,
                "retain_finite_source": True,
                "resume_paused_position": position,
            },
            self.origins,
            valid,
            report,
        )
        try:
            result = await current.ready
            require(
                valid() and not current.ended and current.values.get("pause") is True,
                "playback_failed",
            )
            return result
        except BaseException:
            await self.stop(sid)
            raise

    async def announce(
        self, sid: str, original: Playback, args: dict, valid: Callable[[], bool]
    ) -> dict:
        before = original.snapshot()
        resume = not original.values["pause"]
        duck = resume and not original.temporary_volume and args.get("mode") == "duck"
        level = original.values["volume"]
        quiet = level * args.get("duck_ratio", 0.2)
        fade = args.get("fade_ms", 300)

        async def ramp(start: float, end: float) -> None:
            steps = max(1, fade // 30)
            for step in range(1, steps + 1):
                if fade:
                    await asyncio.sleep(fade / steps / 1000)
                if original.ended or not valid():
                    return
                value = end if step == steps else start + (end - start) * step / steps
                await original.call("set_property", "volume", value)

        require(not original.ended and valid(), "playback_failed")
        result: dict = {}
        try:
            if duck:
                original.temporary_volume = True
                await ramp(level, quiet)
            elif resume:
                self.interrupted.add(sid)
                await original.call("set_property", "pause", True)
            require(not original.ended and valid(), "playback_failed")
            overlay = self.overlays[sid] = Playback(
                original.adapter,
                original.address,
                {
                    "url": args["url"],
                    "volume": args.get("announcement_volume", before["volume"]),
                    "muted": before["muted"],
                },
                self.origins,
                valid,
                result.update,
            )
            try:
                async with asyncio.timeout(120):
                    await overlay.ready
                    await asyncio.shield(overlay.task)
            finally:
                await overlay.close()
                self.overlays.pop(sid, None)
            if duck:
                await ramp(quiet, level)
                duck = False
                original.temporary_volume = False
        finally:
            # The lease lock keeps later user commands behind this cleanup.
            # Leave an unconfirmed overlay for lease cleanup.
            if duck and sid not in self.overlays:
                try:
                    if valid() and not original.ended:
                        await original.call("set_property", "volume", level)
                finally:
                    original.temporary_volume = False
            elif (
                resume
                and sid not in self.overlays
                and sid in self.interrupted
                and valid()
                and not original.ended
            ):
                task = asyncio.current_task()
                if not task or not task.cancelling():
                    await original.call("set_property", "pause", False)
                    original.values["pause"] = False
                    self.interrupted.discard(sid)
        require(valid(), "lease_expired")
        if result.get("error_code"):
            raise Fault(result["error_code"])
        return original.snapshot() if not original.ended else {}

    async def play_overlay(
        self,
        sid: str,
        adapter: str,
        address: str,
        args: dict,
        valid: Callable[[], bool],
    ) -> dict:
        """Play a one-shot announcement onto the exact same verified output sink."""
        require(
            sid not in self.overlays and sid not in self.sendspin_overlays, "busy", 409
        )
        path = adapter if adapter.startswith("pw-") else self.locate(adapter)
        if not path:
            raise Fault("adapter_unavailable", 409)
        require(valid(), "lease_expired")
        result: dict = {}
        overlay = self.sendspin_overlays[sid] = Playback(
            path,
            address,
            {
                "url": args["url"],
                "volume": args["volume"],
                "muted": args["muted"],
            },
            self.origins,
            valid,
            result.update,
        )
        try:
            async with asyncio.timeout(120):
                await overlay.ready
                await asyncio.shield(overlay.task)
        finally:
            await overlay.close()
            if self.sendspin_overlays.get(sid) is overlay:
                self.sendspin_overlays.pop(sid, None)
        require(valid(), "lease_expired")
        if result.get("error_code"):
            raise Fault(result["error_code"])
        return result

    @property
    def can_overlay(self) -> bool:
        return shutil.which("mpv") is not None

    async def stop_overlay(self, sid: str) -> bool:
        overlay = self.sendspin_overlays.get(sid)
        if overlay is None:
            return True
        try:
            await overlay.close()
        except TimeoutError:
            return False
        done = overlay.process is None or overlay.process.returncode is not None
        if done and self.sendspin_overlays.get(sid) is overlay:
            self.sendspin_overlays.pop(sid, None)
        return done

    async def command(
        self,
        sid: str,
        adapter: str,
        address: str,
        cmd: str,
        args: dict,
        valid: Callable[[], bool],
        report: Report,
    ) -> dict:
        if cmd == "play_url":
            await self.stop(sid)
            path = adapter if adapter.startswith("pw-") else self.locate(adapter)
            if not path:
                raise Fault("sink_missing")
            require(valid(), "lease_expired")
            current = self.active[sid] = Playback(
                path, address, args, self.origins, valid, report
            )
            try:
                return await current.ready
            except BaseException:
                await self.stop(sid)
                raise
        playback = self.active.get(sid)
        if cmd in ("announce", "sound_mode"):
            if not playback or playback.ended:
                raise Fault("playback_failed")
            if cmd == "announce":
                return await self.announce(sid, playback, args, valid)
            mode = args["sound_mode"]
            if mode == "Flat":
                await playback.call("af", "clr", "")
            else:
                await playback.call("af", "set", FILTERS[mode])
            return playback.snapshot()
        if cmd in ("pause", "resume"):
            self.interrupted.discard(sid)
            if not playback:
                raise Fault("playback_failed")
            await playback.call("set_property", "pause", cmd == "pause")
            if playback.ended:
                return {}
            playback.values["pause"] = cmd == "pause"
            return playback.snapshot()
        if cmd == "seek":
            if not playback:
                raise Fault("playback_failed")
            await playback.seek(args["position"])
            return {} if playback.ended else playback.snapshot()
        if cmd == "volume_set":
            name, value = "volume", args["volume"] * 100
            changes = {"volume": args["volume"]}
        else:
            name, value = "mute", args["muted"]
            changes = {"muted": args["muted"]}
        if playback:
            if name == "volume":
                playback.temporary_volume = False
            await playback.call("set_property", name, value)
            if sid in self.interrupted and valid() and not playback.ended:
                self.interrupted.discard(sid)
                await playback.call("set_property", "pause", False)
                changes["playback"] = "playing"
        return changes

    def finite_ready(self, speaker_id: str) -> bool:
        """A conservative preflight; suspension rechecks the current MPV state."""
        playback = self.active.get(speaker_id)
        if (
            not playback
            or playback.ended
            or not playback.finite_source_complete
            or not playback.finite_source
        ):
            return False
        position = playback.values.get("time-pos")
        span = playback.seekable
        if type(position) not in (int, float) or span is None:
            return False
        assert isinstance(position, (int, float))
        return bool(math.isfinite(position) and span[0] <= position <= span[1])

    def progress(self, speaker_id: str) -> dict:
        playback = self.active.get(speaker_id)
        return playback.progress() if playback else {}

    async def stop(self, speaker_id: str) -> None:
        """Returns only after the process has gone. Otherwise the lease stays."""
        self.interrupted.discard(speaker_id)
        self.suspended_finite.pop(speaker_id, None)
        overlay = self.overlays.get(speaker_id)
        if overlay:
            await overlay.close()
            self.overlays.pop(speaker_id, None)
        playback = self.active.get(speaker_id)
        if playback:
            await playback.close()
            if self.active.get(speaker_id) is playback:
                del self.active[speaker_id]
