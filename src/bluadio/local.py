"""Commands from this account's terminal. Each one ends when its connection closes.

They borrow an adapter only while no Home Assistant lease uses it and never touch
leases, generations or registered routes.
"""

import asyncio
import io
import json
import math
import struct
import time
import wave
from collections.abc import Awaitable, Callable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from functools import partial
from pathlib import Path

from yarl import URL

from .ledger import Fault, require
from .media import fetch
from .proxy import Proxy

Say = Callable[..., None]
Write = Callable[[bytes], Awaitable[None]]
RATE = 44100
LEAVE = 8.0


def tone() -> bytes:
    """Three short notes at a moderate level."""
    samples = bytearray()
    for pitch in (440.0, 554.37, 659.25):
        for i in range(RATE):
            fade = min(1.0, i / 2000, (RATE - i) / 2000)
            level = 0.25 * fade * math.sin(2 * math.pi * pitch * i / RATE)
            samples += struct.pack("<h", int(level * 32767))
    file = io.BytesIO()
    with wave.open(file, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(bytes(samples))
    return file.getvalue()


async def outlast(task: asyncio.Future, limit: float | None = None) -> bool:
    """Wait for a clean-up even if this command is cancelled meanwhile."""
    clock = asyncio.get_running_loop().time
    end = None if limit is None else clock() + limit
    interrupted = None
    while not task.done() and (end is None or clock() < end):
        try:
            await asyncio.wait((task,), timeout=end and max(0, end - clock()))
        except asyncio.CancelledError as exc:
            interrupted = exc
    if interrupted and task.done():
        raise interrupted
    return task.done()


def feeder(source: str) -> Callable[[Write], Awaitable[None]]:
    if not source:

        async def play_tone(write: Write) -> None:
            await write(await asyncio.to_thread(tone))

        return play_tone
    if source.startswith(("http://", "https://")):
        try:
            origin = str(URL(source).origin())
        except ValueError:
            raise Fault("invalid_argument") from None
        # The person at the terminal approves this one address, not its redirects.
        return lambda write: fetch(source, lambda: [origin], write)
    try:
        # Opening a named pipe would block the service.
        require(Path(source).is_file(), "file_unreadable")
        file = Path(source).open("rb")
    except OSError:
        raise Fault("file_unreadable") from None

    async def play_file(write: Write) -> None:
        with file:
            while chunk := await asyncio.to_thread(file.read, 65536):
                await write(chunk)

    return play_file


def pick(target: str, entries: list[dict]) -> dict | None:
    """Match the address ending, then the whole name, then a part of it."""
    wanted = target.casefold()
    for same in (
        lambda e: e["id"].casefold() == wanted,
        lambda e: e["name"].casefold() == wanted,
        lambda e: wanted in e["name"].casefold(),
    ):
        found = [e for e in entries if same(e)]
        if found:
            require(len({e["address"] for e in found}) == 1, "ambiguous")
            return found[0]
    return None


class Local:
    def __init__(self, proxy: Proxy):
        self.proxy = proxy
        self.radio = proxy.radio
        self.seen: dict[tuple[str, str], dict] = {}
        self.stuck: set[str] = set()
        self.tasks: set[asyncio.Task] = set()
        self.active: set[asyncio.Task] = set()
        self.leaving: dict[str, asyncio.Task] = {}
        self.monitors: set[Say] = set()
        self.closed = False

    async def serve(
        self,
        request: dict,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        inputs: asyncio.Queue = asyncio.Queue()

        def say(**data: object) -> None:
            # A reader that stopped reading must not fill the memory.
            if writer.transport.get_write_buffer_size() < 2**20:
                writer.write(json.dumps(data).encode() + b"\n")

        async def listen() -> None:
            with suppress(ValueError, ConnectionError):
                while line := await reader.readline():
                    inputs.put_nowait(json.loads(line))

        task = asyncio.create_task(self.perform(request, inputs, say))
        listener = asyncio.create_task(listen())
        self.tasks.add(task)
        try:
            await asyncio.wait((task, listener), return_when=asyncio.FIRST_COMPLETED)
            if not task.cancelling():
                task.cancel()
            await asyncio.wait((task,))
            code = None
            if task.cancelled():
                code = "cancelled"
            elif exc := task.exception():
                code = (
                    exc.code
                    if isinstance(exc, Fault)
                    else "timeout"
                    if isinstance(exc, TimeoutError)
                    else "invalid_argument"
                    if isinstance(exc, (KeyError, TypeError, ValueError))
                    else "failed"
                )
            say(done=True, error_code=code)
        finally:
            listener.cancel()
            self.tasks.discard(task)
            await asyncio.gather(listener, return_exceptions=True)

    async def close(self) -> None:
        self.closed = True
        for task in self.tasks:
            # A second cancellation would interrupt a clean-up.
            if not task.cancelling():
                task.cancel()
        if self.tasks:
            await asyncio.wait(self.tasks)
        for task in self.leaving.values():
            task.cancel()
        await asyncio.gather(*self.leaving.values(), return_exceptions=True)

    async def perform(self, request: dict, inputs: asyncio.Queue, say: Say) -> None:
        require(not self.closed, "cancelled")
        action = request["do"]
        if action in ("scan", "pair", "connect", "test", "play"):
            task = asyncio.current_task()
            assert task
            self.active.add(task)
            task.add_done_callback(self.active.discard)
        target = request.get("target") or ""
        if action == "scan":
            seconds = min(60, max(3, int(request.get("seconds") or 15)))
            await self.search(
                await self.free(), seconds, say, everything=bool(request.get("all"))
            )
        elif action == "speakers":
            for entry in await self.known():
                say(event="speaker", **self.public(entry))
        elif action == "pair":
            await self.pair(target, say)
        elif action in ("connect", "test", "play"):
            await self.use(action, target, request, inputs, say)
        elif action == "remove":
            await self.remove(target, say)
        elif action == "stop":
            ending = set(self.active)
            for task in ending:
                if not task.cancelling():
                    task.cancel()
            if ending:
                await asyncio.wait(ending)
            say(event="stopped", count=len(ending))
        elif action == "history":
            rows = self.proxy.db.execute(
                "SELECT result FROM requests ORDER BY rowid DESC LIMIT 20"
            )
            for (body,) in reversed(rows.fetchall()):
                result = json.loads(body)
                say(
                    event="request",
                    **{k: result.get(k) for k in ("kind", "status", "error_code")},
                )
        elif action == "monitor":
            await self.monitor(say)
        else:
            raise Fault("invalid_argument")

    # Adapters

    async def free(self) -> set[str]:
        p = self.proxy

        if not p.scans.radios() and not p.maintenance:
            await p.wake(p.off())
        require(p.scans.radios(), "adapter_unavailable")
        free = p.scans.radios() - p.busy()
        require(free, "busy")
        return free

    @contextmanager
    def hold(self, a: str) -> Iterator[Callable[[], bool]]:
        p = self.proxy
        require(a in p.scans.available(), "adapter_unavailable")
        require(a not in p.busy(), "busy")
        p.local.add(a)
        p.scans.pause(a)
        try:
            yield lambda: a in p.scans.available()
        finally:
            # An unknown radio result keeps the adapter until the service restarts.
            if a not in self.stuck and a not in self.leaving:
                p.local.discard(a)

    # Speakers

    def public(self, entry: dict) -> dict:
        return {k: v for k, v in entry.items() if k not in ("adapter", "address")}

    async def known(self) -> list[dict]:
        try:
            bonds = await self.radio.bonded()
        except (Fault, TimeoutError):
            raise Fault("adapter_unavailable") from None
        registered = {
            (json.loads(body)["adapter_id"], address.upper()): json.loads(body)["name"]
            for body, address in self.proxy.db.execute(
                "SELECT body,address FROM routes"
            )
        }
        return [
            {
                "adapter": a,
                "address": address,
                "id": address[-5:],
                "name": name or "Bluetooth",
                "connected": connected,
                "home_assistant": registered.get((a, address)),
            }
            for a, address, name, connected in sorted(
                bonds, key=lambda b: b[0] in self.proxy.busy()
            )
        ]

    async def paired(self, target: str) -> dict:
        entries = await self.known()
        if not target:
            require(entries, "not_paired")
            require(len({e["address"] for e in entries}) == 1, "ambiguous")
            return entries[0]
        # The name given in Home Assistant works too.
        aliases = [dict(e, name=e["home_assistant"] or e["name"]) for e in entries]
        entry = pick(target, entries) or pick(target, aliases)
        if not entry:
            raise Fault("not_paired")
        return entry

    def recent(self, adapters: set[str]) -> list[dict]:
        limit = time.monotonic() - 600
        return [
            dict(v, adapter=a, address=address)
            for (a, address), v in self.seen.items()
            if a in adapters and v["time"] > limit and v["kind"] != "other"
        ]

    async def search(
        self,
        adapters: set[str],
        seconds: float,
        say: Say,
        everything: bool = False,
        target: str = "",
    ) -> None:
        found = asyncio.Event()

        def observe(a: str, obs: dict) -> None:
            kind = "speaker" if obs["sink"] else "audio" if obs["audio"] else "other"
            if kind == "other" and not everything:
                return
            address = obs["address"].upper()
            old = self.seen.get((a, address), {})
            info = {
                "id": address[-5:],
                "name": obs.get("name") or old.get("name") or "Bluetooth",
                "kind": kind,
            }
            shown = (a, address) in told and all(old.get(k) == info[k] for k in info)
            self.seen[a, address] = info | {"time": time.monotonic()}
            if not shown:
                told.add((a, address))
                say(event="found", rssi=obs.get("rssi"), **info)
            if target and kind != "other":
                with suppress(Fault):
                    if pick(target, [info | {"address": address}]):
                        found.set()

        told: set[tuple[str, str]] = set()
        with ExitStack() as held:
            for a in sorted(adapters):
                held.enter_context(self.hold(a))
            for a in adapters:
                await self.proxy.yield_scan(a)
            say(event="searching", seconds=seconds)
            scans = [
                asyncio.create_task(self.radio.scan(a, partial(observe, a)))
                for a in adapters
            ]
            wait = asyncio.create_task(found.wait())
            try:
                await asyncio.wait(
                    (*scans, wait),
                    timeout=seconds,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                failed = any(s.done() for s in scans)
            finally:
                for task in (*scans, wait):
                    task.cancel()
                await outlast(asyncio.gather(*scans, wait, return_exceptions=True))
            require(not failed, "adapter_unavailable")

    async def pair(self, target: str, say: Say) -> None:
        require(target)
        free = await self.free()
        if entry := pick(target, await self.known()):
            say(event="paired", already=True, **self.public(entry))
            return
        entry = pick(target, self.recent(free))
        if not entry:
            await self.search(free, 30, say, target=target)
            entry = pick(target, self.recent(free))
        if not entry:
            raise Fault("not_found")
        a = entry["adapter"]
        with self.hold(a) as valid:
            await self.proxy.yield_scan(a)
            say(event="pairing", id=entry["id"], name=entry["name"])
            try:
                await self.radio.pair(a, entry["address"], valid)
            except TimeoutError:
                self.stuck.add(a)
                raise Fault("unknown_result") from None
        say(event="paired", already=False, id=entry["id"], name=entry["name"])

    async def remove(self, target: str, say: Say) -> None:
        entry = await self.paired(target)
        # Home Assistant would keep a route without a pairing.
        require(
            not entry["home_assistant"]
            and not self.proxy._is_bond_shared(entry["adapter"], entry["address"]),
            "registered",
        )
        a = entry["adapter"]
        with self.hold(a):
            removal = asyncio.create_task(self.radio.remove(a, entry["address"]))
            try:
                await outlast(removal)
            finally:
                unknown = isinstance(removal.exception(), TimeoutError)
                if unknown:
                    self.stuck.add(a)
            require(not unknown, "unknown_result")
            removal.result()
        self.seen.pop((entry["adapter"], entry["address"]), None)
        say(event="removed", id=entry["id"], name=entry["name"])

    async def use(
        self, action: str, target: str, request: dict, inputs: asyncio.Queue, say: Say
    ) -> None:
        volume = float(request.get("volume", 0.3))
        require(0 <= volume <= 1)
        source = str(request.get("source") or "")
        require(action != "play" or source)
        await self.free()
        entry = await self.paired(target)
        a, address = entry["adapter"], entry["address"]
        feed = None if action == "connect" else feeder(source)
        with self.hold(a) as valid:
            await self.proxy.yield_scan(a)
            say(event="connecting", id=entry["id"], name=entry["name"])
            try:
                async with asyncio.timeout(20):
                    try:
                        await self.radio.connect(a, address, valid)
                    except TimeoutError:
                        self.stuck.add(a)
                        raise Fault("unknown_result") from None
                say(event="connected")
                if feed:
                    await self.play(a, address, feed, volume, valid, inputs, say)
                else:
                    await asyncio.Event().wait()
            finally:
                await self.end(entry, say)

    async def end(self, entry: dict, say: Say) -> None:
        """The adapter stays reserved until the speaker is known to be free."""
        a = entry["adapter"]
        task = asyncio.create_task(self.leave(entry))
        if not await outlast(task, LEAVE):
            self.leaving[a] = task
            task.add_done_callback(partial(self.left, a))
            raise Fault("not_released")
        say(event="left_connected" if entry["connected"] else "disconnected")

    def left(self, a: str, task: asyncio.Task) -> None:
        self.leaving.pop(a, None)
        if not task.cancelled() and a not in self.stuck:
            self.proxy.local.discard(a)

    async def leave(self, entry: dict) -> None:
        """Repeat until confirmed. A speaker may drop its link after the reply."""
        a = entry["adapter"]
        while True:
            with suppress(Exception):
                if audio := self.proxy.runtime.audio:
                    await audio.stop(f"local:{a}")
                if entry["connected"]:
                    return
                if await self.radio.disconnect(a, entry["address"]):
                    return
            await asyncio.sleep(0.5)

    async def play(
        self,
        a: str,
        address: str,
        feed: Callable[[Write], Awaitable[None]],
        volume: float,
        valid: Callable[[], bool],
        inputs: asyncio.Queue,
        say: Say,
    ) -> None:
        audio = self.proxy.runtime.audio
        if not audio:
            raise Fault("sink_missing")
        ended: asyncio.Future = asyncio.get_running_loop().create_future()

        last: dict = {}

        def report(changes: dict) -> None:
            if not changes.get("ended"):
                # Home Assistant also wants to know when a duration is confirmed.
                if changes != last:
                    say(event="playback", **changes)
                last.update(changes)
            elif not ended.done():
                ended.set_result(changes["error_code"])

        async def send(cmd: str, args: dict) -> None:
            changes = await audio.command(
                f"local:{a}", a, address, cmd, args, valid, report
            )
            say(event="playback", **changes)

        try:
            await send(
                "play_url", {"url": "", "feed": feed, "volume": volume, "muted": False}
            )
        except Fault as exc:
            # The speaker did connect, so do not blame it.
            raise Fault(
                "player_timeout" if exc.code == "timeout" else exc.code
            ) from None
        while not ended.done():
            line = asyncio.create_task(inputs.get())
            try:
                await asyncio.wait((line, ended), return_when=asyncio.FIRST_COMPLETED)
            finally:
                line.cancel()
            if ended.done():
                break
            b = line.result()
            cmd = b["command"]
            require(cmd in ("pause", "resume", "volume_set", "mute_set"))
            args = {k: b[k] for k in ("volume", "muted") if k in b}
            if cmd == "volume_set":
                require(0 <= float(args["volume"]) <= 1)
            await send(cmd, args)
        if code := ended.result():
            raise Fault(code)
        say(event="finished")

    # Debugging

    def tap(self, kind: str, data: dict) -> None:
        for say in tuple(self.monitors):
            say(event="trace", kind=kind, data=data)

    async def monitor(self, say: Say) -> None:
        for a in self.proxy.scans.adapters.values():
            say(event="trace", kind="adapter", data=a)
        self.monitors.add(say)
        try:
            await asyncio.Event().wait()
        finally:
            self.monitors.discard(say)
