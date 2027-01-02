"""Serialize changes before yielding to the radio. Never resume work after restart."""

import asyncio
import json
import sys
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from uuid import uuid4

from .device_info import sanitize_device_info
from .ledger import Fault, Ledger, integer, lookup, require, signature, uuid
from .media import allowed
from .player import FILTERS
from .quality import CODECS, WIRED
from .runtime import Database, Runtime
from .scans import Scans

CONNECTION_ERRORS = {
    "disconnected",
    "sink_missing",
    "timeout",
    "bond_missing",
    "unsupported_profile",
    "adapter_unavailable",
}


# A speaker that connected by itself may stay silent this long. An app that has just
# connected it gets time to start playing.
QUIET = 10.0
# Some speakers connect again at once. Give up for a while instead of fighting them.
TRIES, WINDOW = 3, 600.0
# Playback waits for a disconnect. Home Assistant gives up on a reply after 10 seconds.
PARTING = 8.0


def alias(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 256:
        raise Fault("invalid_argument", 422)
    return value.strip() or None


class Proxy:
    def __init__(self, runtime: Runtime, emit: Callable[[str, dict], None]):
        assert isinstance(runtime.store, Database) and runtime.bluetooth
        self.runtime = runtime
        self.db = runtime.store.db
        self.radio = runtime.bluetooth
        self.publish = emit
        self.book = Ledger(self.db, runtime.clock, runtime.store.identity())
        self.scans = Scans(
            runtime.store.identity(),
            self.radio,
            runtime.clock,
            runtime.store.session,
            emit,
        )
        self.work: dict[str, asyncio.Task] = {}
        self.clean: dict[str, asyncio.Task] = {}
        self.speakers: dict[str, dict] = {}
        self.last_errors: dict[str, dict] = {}
        self.reported_errors: dict[str, str] = {}
        self.removing: set[str] = set()
        self.ready = False
        self.maintenance = False
        self.boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        self.tasks: dict[str, set[asyncio.Task]] = {}
        self.stopping: dict[str, tuple[dict, str]] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.connect_deadline: dict[str, float] = {}
        self.announcements: dict[str, set[asyncio.Task]] = {}
        self.hold: set[str] = set()
        self.playing: dict[str, str] = {}
        self.announced: dict[str, str] = {}
        self.endings: set[asyncio.Task] = set()
        self.wakes: dict[str, int] = {}
        self.local: set[str] = set()  # Adapters used from the terminal.
        self.disconnecting: set[str] = set()
        self.told: dict[str, str] = {}  # Each speaker's connection last announced.
        self.reported_output: dict[str, tuple[list[str], dict | None]] = {}
        self.output_misses = 0
        self.silent: dict[str, float] = {}  # Unwanted silent links, since when.
        self.ended: dict[str, list[float]] = {}  # When such links were ended.
        self.parting: dict[str, asyncio.Event] = {}  # Adapters ending one now.
        self.missed = 0  # Refreshes in a row that BlueZ did not answer.
        self.ble_shared: Callable[[str, str], bool] | None = None
        self.bond_shared: Callable[[str, str], bool] | None = None
        self.set_device_volume: (
            Callable[[dict, str, dict, Callable[[], bool]], Awaitable[None]] | None
        ) = None
        self.device_volume_report: Callable[[dict, str], dict] | None = None
        self.mark_mpv_volume: Callable[[str, str], None] | None = None
        self.device_volume_leases: set[str] = set()
        self.finite_holds: dict[str, dict] = {}
        self.finite_device_valid: Callable[..., bool] | None = None
        self.finite_device_for_lease: Callable[[dict], bool] | None = None
        self.finite_revoke: Callable[[str], None] | None = None
        self.device_busy: Callable[[], set[str]] | None = None
        self.ble_audio_allowed: Callable[[str], bool] | None = None
        self.ble_role: Callable[[str], str] | None = None
        self.on_adapters: Callable[[dict[str, dict]], object] | None = None
        self.sendspin: object | None = None
        self.handoff_locks: dict[str, asyncio.Lock] = {}
        self.audio_input_busy: Callable[[str], bool] | None = None

    def sync_ble_roles(self) -> None:
        """Immediately reflect narrowed BLE roles in audio adapter availability."""
        if not self.ble_audio_allowed:
            return
        for a, v in list(self.scans.adapters.items()):
            if not a.startswith("pw-") and not self.ble_audio_allowed(a):
                role = self.ble_role(a) if self.ble_role else "disabled"
                updated = dict(v, available=False, error_code=role or "disabled")
                if updated != v:
                    self.scans.adapters[a] = updated
                    self.emit("adapter.updated", updated)
                self.scans.pause(a)

    def _sync_avrcp_playback(self, adapter_id: str) -> None:
        if adapter_id.startswith("pw-"):
            return
        setter = getattr(self.radio, "set_avrcp_playback_status", None)
        if not callable(setter):
            return
        status = "idle"
        for sid, body in self.db.execute("SELECT sid, body FROM routes"):
            route = json.loads(body)
            if route.get("adapter_id") != adapter_id:
                continue
            playback = self.speakers.get(sid, {}).get(
                "playback", route.get("playback", "idle")
            )
            if playback == "playing":
                status = "playing"
                break
            if playback == "paused":
                status = "paused"
        with suppress(Exception):
            setter(adapter_id, status)

    def emit(self, kind: str, data: dict) -> None:
        sid = data.get("speaker_id")
        code = data.get("error_code")
        if (
            sid
            and kind in ("command.finished", "speaker.updated")
            and code
            and code != "cancelled"
        ):
            if kind == "command.finished" or self.reported_errors.get(sid) != code:
                self.reported_errors[sid] = code
                self.last_errors[sid] = {
                    "at": time.time(),
                    "code": code,
                    "operation": "command"
                    if kind == "command.finished"
                    else "playback",
                }
        if kind in ("speaker.added", "speaker.updated"):
            if sid and not code:
                self.reported_errors.pop(sid, None)
            if sid in self.last_errors:
                data = {**data, "last_error": dict(self.last_errors[sid])}
            if "connection" in data:
                self.told[data["speaker_id"]] = data["connection"]
                self.reported_output[data["speaker_id"]] = (
                    data.get("output_options", []),
                    data.get("a2dp_delay"),
                )
            if isinstance(data.get("adapter_id"), str):
                self._sync_avrcp_playback(data["adapter_id"])
        self.publish(kind, data)

    def linked(self, adapter: str, address: str) -> bool | None:
        """The cached answer outlives one missed refresh, but not a lasting outage."""
        if adapter.startswith("pw-"):
            return adapter == address and adapter in self.scans.available()
        linked = self.radio.linked(adapter, address)
        return False if linked and self.missed >= 3 else linked

    @contextmanager
    def pending(self, lid: str) -> Iterator[None]:
        with self.db:
            self.db.execute("INSERT INTO radio_pending VALUES(?,?)", (lid, self.boot))
        try:
            yield
        except (Fault, asyncio.CancelledError):
            with self.db:
                self.db.execute("DELETE FROM radio_pending WHERE lid=?", (lid,))
            raise
        else:
            with self.db:
                self.db.execute("DELETE FROM radio_pending WHERE lid=?", (lid,))

    def track(self, lid: str, task: asyncio.Task, b: dict, sid: str) -> None:
        active = self.tasks.setdefault(lid, set())
        active.add(task)
        self.work[lid] = task

        def done(t: asyncio.Task) -> None:
            active.discard(t)
            if self.work.get(lid) is t:
                self.work.pop(lid, None)
            if t.cancelled():
                result = self.book.request(b["request_id"])
                if result and result["status"] == "pending":
                    self.finish_command(b, sid, "cancelled")

        task.add_done_callback(done)

    async def refresh(self) -> None:
        try:
            async with asyncio.timeout(6):
                adapters = {v["adapter_id"]: v for v in await self.radio.adapters()}
            self.missed = 0
        except Exception:
            adapters = {}
            self.missed += 1
        if self.runtime.outputs:
            try:
                adapters.update(
                    {v["adapter_id"]: v for v in await self.runtime.outputs()}
                )
                self.output_misses = 0
            except Exception as err:
                self.output_misses += 1
                # A failed snapshot is not a removal. Active players still monitor links.
                if self.output_misses < 3:
                    adapters.update(
                        {
                            a: v
                            for a, v in self.scans.adapters.items()
                            if a.startswith("pw-")
                        }
                    )
                if self.output_misses == 1:
                    print(
                        f"Cannot list audio outputs ({type(err).__name__}). Check pw-dump as the service user.",
                        file=sys.stderr,
                        flush=True,
                    )
        old = self.scans.adapters
        self.scans.adapters = adapters
        if self.ble_audio_allowed:
            for a, v in list(adapters.items()):
                if not a.startswith("pw-") and not self.ble_audio_allowed(a):
                    role = self.ble_role(a) if self.ble_role else "disabled"
                    adapters[a] = dict(
                        v, available=False, error_code=role or "disabled"
                    )
        self.ready = True
        for a in old.keys() | adapters.keys():
            if old.get(a) != adapters.get(a):
                self.emit(
                    "adapter.updated", adapters.get(a) or dict(old[a], available=False)
                )
        if self.on_adapters:
            with suppress(Exception):
                result = self.on_adapters(adapters)
                if asyncio.iscoroutine(result):
                    async with asyncio.timeout(5):
                        await result
        try:
            self.notice_links()
        except Exception as err:  # Reporting must not end the adapter checks.
            print(f"Connection report failed: {type(err).__name__}", flush=True)

    def notice_links(self) -> None:
        """Announce idle speakers that connected or disconnected by themselves."""
        live = {x["speaker_id"] for x in self.book.live()}
        rows = self.db.execute("SELECT sid, body, address FROM routes").fetchall()
        self.told = {sid: self.told[sid] for sid, *_ in rows if sid in self.told}
        self.reported_output = {
            sid: self.reported_output[sid]
            for sid, *_ in rows
            if sid in self.reported_output
        }
        for sid, body, address in rows:
            route = json.loads(body)
            if sid not in live and self.linked(route["adapter_id"], address) is None:
                continue
            speaker = self.speaker(sid)
            known = {**route, **self.speakers.get(sid, {})}["connection"]
            if (
                sid not in live and speaker["connection"] != self.told.get(sid, known)
            ) or (
                speaker["output_options"],
                speaker.get("a2dp_delay"),
            ) != self.reported_output.get(sid, ([], None)):
                self.emit("speaker.updated", speaker)

    async def monitor(self) -> None:
        while True:
            await self.refresh()
            await self.rouse()
            try:
                await self.end_unwanted()
            except Exception as err:  # It must not end the adapter checks.
                print(f"Idle disconnect failed: {type(err).__name__}", flush=True)
            await asyncio.sleep(5)

    def unwanted(self, a: str, address: str) -> bool:
        """A silent link nobody asked for. If anything is uncertain, leave it alone."""
        return bool(
            self.runtime.quiet
            and not a.startswith("pw-")
            and not self.missed
            and not self.output_misses
            and a in self.scans.available()
            and a not in self.busy()
            and a not in self.scans.tasks  # It would end a search early.
            and self.linked(a, address)
            and self.runtime.quiet(a, address)
            and not (self.ble_shared and self.ble_shared(a, address))
        )

    async def parted(self, adapter: object) -> None:
        """Let a playback or search wait for the disconnect instead of refusing it."""
        if isinstance(adapter, str) and (event := self.parting.get(adapter)):
            with suppress(TimeoutError):
                async with asyncio.timeout(PARTING):
                    await event.wait()

    async def end_unwanted(self) -> None:
        """Disconnect an idle speaker that connected although keep_connected is off.

        One each time. The next needs a new look at PipeWire, and whoever waited for
        this disconnect must get the adapter first.
        """
        now = self.runtime.clock()
        rows = {
            sid: (json.loads(body)["adapter_id"], address)
            for sid, body, address in self.db.execute(
                "SELECT sid, body, address FROM routes"
            )
            if not json.loads(body).get("keep_connected")
        }
        self.silent = {
            sid: self.silent.get(sid, now)
            for sid, row in rows.items()
            if self.unwanted(*row)
        }
        self.ended = {
            sid: recent
            for sid, times in self.ended.items()
            if (recent := [t for t in times if now - t < WINDOW])
        }
        for sid, since in list(self.silent.items()):
            a, address = rows[sid]
            times = self.ended.get(sid, [])
            if now - since < QUIET or len(times) >= TRIES:
                continue
            self.ended[sid] = [*times, now]
            self.silent.pop(sid, None)
            self.removing.add(a)  # No playback may start on it meanwhile.
            self.parting[a] = asyncio.Event()
            try:
                if self.ble_shared and self.ble_shared(a, address):
                    continue
                with suppress(Fault, TimeoutError):
                    async with asyncio.timeout(PARTING):
                        if await self.radio.disconnect(a, address):
                            self.speakers.get(sid, {}).pop("connection", None)
                            print(
                                f"Disconnected idle speaker {address[-5:]}: "
                                "keep connected is off",
                                flush=True,
                            )
            finally:
                self.removing.discard(a)
                self.parting.pop(a).set()
            if len(times) + 1 == TRIES:
                print(
                    f"Speaker {address[-5:]} keeps connecting. "
                    "Leaving it connected for up to 10 minutes",
                    flush=True,
                )
            return

    def off(self) -> set[str]:
        return {
            a
            for a, v in self.scans.adapters.items()
            if v.get("error_code") == "powered_off"
            and (
                a.startswith("pw-")
                or self.ble_audio_allowed is None
                or self.ble_audio_allowed(a)
            )
        }

    async def wake(self, adapters: set[str]) -> None:
        """Finish before Home Assistant stops waiting for the reply after 10 seconds."""
        with suppress(TimeoutError):
            async with asyncio.timeout(8):
                await asyncio.gather(
                    *(self.radio.power(a) for a in adapters), return_exceptions=True
                )
                await self.refresh()
        self.settle()

    def settle(self) -> None:
        """Leave alone what has been on, and everything once one adapter is usable."""
        known = self.scans.adapters.keys()
        for a in known if self.scans.radios() else known - self.off():
            self.wakes[a] = 0

    async def rouse(self) -> None:
        """Turn adapters on once after the service starts, if none is usable.

        Later only a requested scan turns one on again.
        """
        self.settle()
        due = {a for a in self.off() if self.wakes.setdefault(a, 6)}
        if due and not self.scans.radios() and not self.maintenance:
            for a in due:
                self.wakes[a] -= 1
            await self.wake(due)

    def audio_busy(self) -> set[str]:
        if self.maintenance:
            return set(self.scans.adapters)
        live = {x["adapter_id"] for x in self.book.live()}
        return live | self.removing | self.local

    def busy(self) -> set[str]:
        extra = self.device_busy() if self.device_busy else set()
        return self.audio_busy() | extra

    def tick(self, enabled: bool, subscribed: bool) -> None:
        for lease in self.book.live():
            lid = lease["lease_id"]
            if self.runtime.clock() >= self.connect_deadline.get(
                lid, float("inf")
            ) and self.book.valid(lid):
                self.release(lease)
            elif not self.book.valid(lid) or (
                self.ready and lease["adapter_id"] not in self.scans.available()
            ):
                if lease["status"] == "active":
                    reason = (
                        "the audio output became unavailable"
                        if self.book.valid(lid)
                        else "Home Assistant stopped renewing it"
                    )
                    print(f"Ended {lease['purpose']}: {reason}", flush=True)
                self.release(lease)
        self.scans.tick(self.busy(), enabled, subscribed)

    def state(self) -> dict:
        live = self.book.live()
        return {
            "adapters": [
                dict(
                    v,
                    active_speaker_ids=[
                        x["speaker_id"] for x in live if x["adapter_id"] == a
                    ],
                )
                for a, v in self.scans.adapters.items()
            ],
            "speakers": [
                self.speaker(row[0])
                for row in self.db.execute("SELECT sid FROM routes")
            ],
            "candidates": [
                self.scans.public(c)
                for c in self.scans.found.values()
                if c["expires"] > self.runtime.clock()
            ],
            "leases": live,
            "maintenance": self.maintenance,
        }

    def speaker(self, sid: str) -> dict:
        route = lookup(self.db, "SELECT body FROM routes WHERE sid=?", uuid(sid))
        if not route:
            raise Fault("not_found", 404)
        state = {
            "keep_connected": False,
            **route,
            **self.speakers.get(sid, {}),
            "player_extensions": 1,
            "announcement_options": 1,
            "output_preferences": 1,
            "position": None,
            "duration": None,
            "seekable": None,
        }
        (address,) = self.db.execute(
            "SELECT address FROM routes WHERE sid=?", (sid,)
        ).fetchone()
        if "connection" not in self.speakers.get(sid, {}) or not any(
            x["speaker_id"] == sid for x in self.book.live()
        ):
            # Only reported. Playback decides from what it connected itself.
            linked = self.linked(route["adapter_id"], address)
            if linked is not None:
                state["connection"] = "connected" if linked else "disconnected"
        if (
            self.runtime.output_delay
            and not self.missed
            and not route["adapter_id"].startswith("pw-")
            and state["connection"] == "connected"
        ):
            delay = self.runtime.output_delay(route["adapter_id"], address)
            if delay is not None:
                state["a2dp_delay"] = delay
        state["output_options"] = (
            self.runtime.output_options(route["adapter_id"], address)
            if self.runtime.output_options
            and not self.output_misses
            and state["connection"] == "connected"
            else []
        )
        if self.runtime.audio and state["playback"] != "idle":
            state.update(self.runtime.audio.progress(sid))
            finite_ready = getattr(self.runtime.audio, "finite_ready", None)
            if self.finite_device_valid and callable(finite_ready):
                state["finite_headset_ready"] = finite_ready(sid)
        active_lease = next(
            (x for x in self.book.live() if x.get("speaker_id") == sid), None
        )
        state["source"] = (
            active_lease.get("source", "mpv")
            if active_lease and active_lease.get("purpose") == "playback"
            else None
        )
        if sid in self.last_errors:
            state["last_error"] = dict(self.last_errors[sid])
        if state["source"] == "sendspin" and active_lease:
            metrics = getattr(self.sendspin, "playback_metrics", None)
            if metrics:
                state["playback_metrics"] = metrics(active_lease)
        merged_info = sanitize_device_info(route.get("device_info"))
        if live_info := self._live_device_info(route["adapter_id"], address):
            merged_info.update(live_info)
        if merged_info:
            state["device_info"] = merged_info
        return state

    def _live_device_info(self, adapter_id: str, address: str) -> dict[str, str]:
        if adapter_id.startswith("pw-"):
            return sanitize_device_info(
                self.scans.adapters.get(adapter_id, {}).get("device_info")
            )
        getter = getattr(self.radio, "device_metadata", None)
        if callable(getter):
            return sanitize_device_info(getter(adapter_id, address))
        return {}

    def acquire(self, b: dict, controller: str) -> dict:
        # A repeated request still gets its recorded result from the ledger.
        extra = self.device_busy() if self.device_busy else set()
        borrowed = b.get("adapter_id") in (self.local | extra)
        existing = self.book.request(b["request_id"])
        if (self.maintenance or borrowed) and not existing:
            raise Fault("busy")
        is_sendspin = b.get("purpose") == "playback" and b.get("source") == "sendspin"
        if is_sendspin and not existing:
            require(self.sendspin is not None, "unsupported_feature", 409)
            validate = getattr(self.sendspin, "validate_acquire", None)
            assert callable(validate)
            validate(b)
        lease = self.book.acquire(b, controller, self.scans.available() - self.removing)
        self.scans.pause(lease["adapter_id"])
        if is_sendspin and not existing:
            sid = lease["speaker_id"]
            lid = lease["lease_id"]
            row = self.db.execute(
                "SELECT address FROM routes WHERE sid=?", (sid,)
            ).fetchone()
            assert row
            address = row[0]
            with self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO operations VALUES(?,?,0,?)",
                    (lid, address, b["request_id"]),
                )
            activate = getattr(self.sendspin, "activate_lease", None)
            assert callable(activate)
            try:
                activate(lease, address)
            except Exception:
                self.release(lease)
                raise
            self.speakers.setdefault(sid, {}).update(
                connection="connected",
                lease_id=lid,
                generation=lease["generation"],
                command_seq=0,
                playback="buffering",
                error_code=None,
            )
            self.emit("speaker.updated", self.speaker(sid))
        self.announce(lease["lease_id"])
        return lease

    async def handoff(self, lid: str, b: dict, controller: str) -> dict:
        """Conditionally release an active playback lease for switching sources.

        Never stops a protected session (group/unknown scope, paused, announcement,
        active capture/call, draining, or a Bluetooth link that would drop).
        """
        rid = uuid(b["request_id"])
        require(b.get("controller_id") == controller, "forbidden", 403)
        device_key = b["device_key"]
        gen = integer(b["generation"])
        target_source = b["target_source"]
        require(target_source in ("mpv", "sendspin"))
        target_request_id = b.get("target_request_id")
        if target_source == "sendspin":
            require(isinstance(target_request_id, str))
            assert isinstance(target_request_id, str)
            uuid(target_request_id)
        else:
            require(target_request_id is None)
        fp = signature({"handoff": lid, "body": b})

        def _handoff_reply(
            lease_state: dict,
            status: str,
            confirmed: bool,
            link_ok: bool,
            err: str | None,
        ) -> dict:
            identity = {
                k: lease_state[k]
                for k in (
                    "controller_id",
                    "bridge_id",
                    "speaker_id",
                    "device_key",
                    "adapter_id",
                    "route_id",
                    "purpose",
                    "generation",
                    "source",
                    "source_request_id",
                )
                if k in lease_state
            }
            return {
                **identity,
                "lease_id": lid,
                "request_id": rid,
                "target_source": target_source,
                "status": status,
                "termination_confirmed": confirmed,
                "link_preserved": link_ok,
                "error_code": err,
            }

        previous = self.book.request(rid, fp)
        if previous:
            return _handoff_reply(
                self.book.get(lid),
                previous["status"],
                previous["status"] == "released",
                bool(previous.get("link_preserved")),
                previous.get("error_code"),
            )
        async with self.handoff_locks.setdefault(lid, asyncio.Lock()):
            previous = self.book.request(rid, fp)
            if previous:
                return _handoff_reply(
                    self.book.get(lid),
                    previous["status"],
                    previous["status"] == "released",
                    bool(previous.get("link_preserved")),
                    previous.get("error_code"),
                )
            lease = self.book.get(lid)
            require(
                self.book.valid(lid)
                and lease.get("status") == "active"
                and lease.get("purpose") == "playback"
                and lease.get("controller_id") == controller
                and lease.get("device_key") == device_key
                and lease.get("generation") == gen,
                "lease_expired",
                409,
            )
            current_source = lease.get("source", "mpv")
            require(current_source != target_source, "preemption_blocked", 409)
            require(self.sendspin is not None, "unsupported_feature", 409)
            require(not self.maintenance, "preemption_blocked", 409)
            sid = lease["speaker_id"]
            adapter = lease["adapter_id"]
            require(
                adapter not in (self.removing | self.local), "preemption_blocked", 409
            )
            require(lid not in self.finite_holds, "preemption_blocked", 409)
            require(not self.announcements.get(lid), "preemption_blocked", 409)
            overlays = (
                getattr(self.runtime.audio, "overlays", {})
                if self.runtime.audio
                else {}
            )
            require(sid not in overlays, "preemption_blocked", 409)
            if self.audio_input_busy and self.audio_input_busy(sid):
                raise Fault("preemption_blocked", 409)
            speaker_state = self.speakers.get(sid, {})
            require(
                speaker_state.get("playback") != "paused", "preemption_blocked", 409
            )
            route = lookup(self.db, "SELECT body FROM routes WHERE sid=?", sid)
            require(
                route is not None and route.get("route_id") == lease.get("route_id"),
                "route_mismatch",
                412,
            )
            assert route is not None
            row = self.db.execute(
                "SELECT address FROM routes WHERE sid=?", (sid,)
            ).fetchone()
            require(row is not None, "route_mismatch", 412)
            assert row is not None
            address = row[0]
            wired = adapter.startswith("pw-")
            if not wired:
                require(
                    bool(route.get("keep_connected"))
                    and self.speaker(sid).get("connection") == "connected",
                    "preemption_blocked",
                    409,
                )
            check = getattr(self.sendspin, "check_handoff", None)
            assert callable(check)
            is_announcing = getattr(self.sendspin, "is_announcing", None)
            if callable(is_announcing) and is_announcing(sid):
                raise Fault("preemption_blocked", 409)
            check(lease, target_source, target_request_id, b.get("group_id"))
            with self.db:
                self.book.record(rid, fp, "handoff", lid)
            self.disconnecting.discard(lid)
            self.release(lease)
            try:
                async with asyncio.timeout(8):
                    while lid in self.clean:
                        await asyncio.sleep(0.05)
            except TimeoutError:
                pass
            state = self.book.get(lid)
            confirmed = (
                state.get("status") == "released"
                and state.get("termination_confirmed") is True
            )
            link_ok = bool(confirmed and self.linked(adapter, address))
            if confirmed:
                with self.db:
                    self.book.finish(rid, "released", None, link_preserved=link_ok)
            else:
                with self.db:
                    self.book.finish(rid, "draining", "draining", link_preserved=False)
            return _handoff_reply(
                state,
                str(state.get("status")),
                confirmed,
                link_ok,
                None if confirmed else "draining",
            )

    def announce(self, lid: str) -> None:
        """Quarantined leases are retried often but reported once per status."""
        lease = self.book.get(lid)
        if self.announced.get(lid) == lease["status"]:
            return
        self.announced[lid] = lease["status"]
        self.emit(
            "lease.updated",
            {
                k: lease[k]
                for k in (
                    "device_key",
                    "speaker_id",
                    "lease_id",
                    "generation",
                    "purpose",
                    "adapter_id",
                    "status",
                    "ttl_s",
                )
                if k in lease
            },
        )

    def released(self, lid: str) -> None:
        if lid in self.device_volume_leases:
            self.device_volume_leases.discard(lid)
            lease = self.book.get(lid)
            route = self.db.execute(
                "SELECT address FROM routes WHERE sid=?", (lease["speaker_id"],)
            ).fetchone()
            if route and self.mark_mpv_volume:
                self.mark_mpv_volume(lease["adapter_id"], route[0])
        self.book.released(lid)
        self.disconnecting.discard(lid)
        self.announcements.pop(lid, None)
        self.hold.discard(lid)
        self.playing.pop(lid, None)
        self.announce(lid)
        self.announced.pop(lid, None)

    def release(self, lease: dict) -> dict:
        lid = lease["lease_id"]
        self.revoke_finite(lid)
        result = self.book.get(lid)
        if result["status"] == "active":
            result = self.book.cancel(lid, lease["device_key"], lease["generation"])
        if result["status"] == "draining" and lid not in self.clean:
            if not self.operation(lid):
                self.released(lid)
            else:
                self.announce(lid)
                for task in self.tasks.get(lid, set()) | (
                    {self.work[lid]} if lid in self.work else set()
                ):
                    if task is not asyncio.current_task() and not task.cancelling():
                        task.cancel()
                self.clean[lid] = asyncio.create_task(self.drain(lease))
        return self.book.get(lid)

    def operation(self, lid: str) -> tuple | None:
        return self.db.execute(
            "SELECT address,sequence,rid FROM operations WHERE lid=?", (lid,)
        ).fetchone()

    async def drain(self, lease: dict) -> None:
        lid = lease["lease_id"]
        sid = lease["speaker_id"]
        try:
            active = self.tasks.get(lid, set()) | (
                {self.work[lid]} if lid in self.work else set()
            )
            if active:
                await asyncio.gather(*active, return_exceptions=True)
            self.work.pop(lid, None)
            self.tasks.pop(lid, None)
            self.locks.pop(lid, None)
            if self.db.execute(
                "SELECT 1 FROM radio_pending WHERE lid=? AND boot IN (?, '')",
                (lid, self.boot),
            ).fetchone():
                return
            op = self.operation(lid)
            assert op
            address, _, rid = op
            result = self.book.request(rid)
            if lid not in self.stopping and result and result["status"] == "pending":
                with self.db:
                    self.book.finish(rid, "cancelled", "cancelled")
            if self.runtime.audio and lease["purpose"] == "playback":
                if lease.get("source") == "sendspin" and self.sendspin:
                    stop_lease = getattr(self.sendspin, "stop_lease", None)
                    assert callable(stop_lease)
                    stopped = await stop_lease(lease)
                    if not stopped:
                        return
                else:
                    await self.runtime.audio.stop(sid)
            prev = self.speakers.get(sid, {})
            was_connected = prev.get("connection") == "connected"
            route = lookup(self.db, "SELECT body FROM routes WHERE sid=?", sid)
            keep = (
                lid not in self.disconnecting
                and was_connected
                and lease["adapter_id"] in self.scans.available()
                and prev.get("error_code") not in CONNECTION_ERRORS
                and bool(route and route.get("keep_connected"))
            )
            if not keep and not lease["adapter_id"].startswith("pw-"):
                async with asyncio.timeout(12):
                    if not await self.radio.disconnect(lease["adapter_id"], address):
                        shared_ok = bool(
                            self.ble_shared
                            and self.ble_shared(lease["adapter_id"], address)
                        ) and (
                            lease["adapter_id"],
                            address.upper(),
                        ) in getattr(self.radio, "last_shared_profile_released", ())
                        if not shared_ok:
                            return
            self.released(lid)
            if lid in self.stopping:
                self.finish_command(*self.stopping.pop(lid), None)
            code = self.speakers.pop(sid, {}).get("error_code")
            state: dict = {}
            if keep:
                state["connection"] = "connected"
            if code:
                state["error_code"] = code
            if state:
                self.speakers[sid] = state
            if lease["purpose"] == "playback" or keep:
                self.emit("speaker.updated", self.speaker(sid))
        except Exception:
            # An unconfirmed disconnect remains quarantined.
            return
        finally:
            self.clean.pop(lid, None)

    async def wait_release(self, lid: str) -> dict:
        if lid in self.clean:
            await asyncio.wait([self.clean[lid]], timeout=1)
        return self.book.get(lid)

    async def stop(self) -> None:
        for lease in self.book.live():
            self.release(lease)
        await self.scans.close()
        await asyncio.gather(*self.clean.values(), return_exceptions=True)

    def job(self, jid: str) -> dict:
        result = lookup(self.db, "SELECT result FROM requests WHERE job=?", uuid(jid))
        if result is None:
            raise Fault("not_found", 404)
        return result

    def pair(self, b: dict, match: str | None) -> dict:
        rid = uuid(b["request_id"])
        fp = signature({"pair": b, "match": match})
        previous = self.book.request(rid, fp)
        if previous:
            return {"job_id": previous["job_id"]}
        lease = self.book.active(b, "pair")
        lid = lease["lease_id"]
        require(not self.operation(lid), "busy", 409)
        address = self.scans.candidate(b, lease)
        integer(b["name_revision"])
        alias(b.get("display_name"))
        keep = b.get("keep_connected", False)
        require(type(keep) is bool)
        current = lookup(
            self.db, "SELECT body FROM routes WHERE sid=?", lease["speaker_id"]
        )
        if current or match:
            require(current and current["route_id"] == match, "route_mismatch", 412)
            assert current
            require(
                b["name_revision"] >= current["name_revision"], "stale_revision", 409
            )
            if b["name_revision"] == current["name_revision"]:
                require(
                    alias(b.get("display_name")) == current["display_name"],
                    "stale_revision",
                    409,
                )
        jid = str(uuid4())
        with self.db:
            self.book.record(rid, fp, "pairing", lid, job_id=jid)
            self.db.execute(
                "INSERT INTO operations VALUES(?,?,0,?)", (lid, address, rid)
            )
        self.work[lid] = asyncio.create_task(self.pair_task(b, lease, address))
        return {"job_id": jid}

    async def yield_scan(self, adapter: str) -> None:
        task = self.scans.tasks.get(adapter)
        if task:
            await asyncio.gather(task, return_exceptions=True)

    async def pair_task(self, b: dict, lease: dict, address: str) -> None:
        lid = lease["lease_id"]
        sid = lease["speaker_id"]
        a = lease["adapter_id"]
        rid = b["request_id"]
        made = False
        saved = False

        def valid() -> bool:
            return self.book.valid(lid) and a in self.scans.available()

        try:
            async with asyncio.timeout(55):
                await self.yield_scan(a)
                require(valid(), "lease_expired", 409)
                self.scans.candidate(b, lease)
                name = self.scans.found[b["candidate_id"]]["data"]["name"]
                wired = a.startswith("pw-")
                if not wired:
                    with self.pending(lid):
                        made = await self.radio.pair(a, address, valid)
                    require(valid(), "lease_expired", 409)
                    with self.pending(lid):
                        await self.radio.connect(a, address, valid)
                require(valid(), "lease_expired", 409)
                display = alias(b.get("display_name"))
                route = str(uuid4())
                data = {
                    "adapter_id": a,
                    "device_key": lease["device_key"],
                    "speaker_id": sid,
                    "route_id": route,
                    "bond_state": "local" if wired else "paired",
                    "name_revision": b["name_revision"],
                    "device_name": name,
                    "display_name": display,
                    "name": display or name,
                    "connection": "disconnected",
                    "keep_connected": not wired
                    and bool(b.get("keep_connected", False)),
                    "playback": "idle",
                    "volume": 0.5,
                    "muted": False,
                    "error_code": None,
                    "lease_id": None,
                    "generation": None,
                    "command_seq": None,
                }
                if wired:
                    data.update(
                        output_type=self.scans.adapters[a]["output_type"],
                        connection="connected",
                    )
                if info := self._live_device_info(a, address):
                    data["device_info"] = info
                with self.db:
                    old = self.db.execute(
                        "SELECT body,owned FROM routes WHERE sid=?", (sid,)
                    ).fetchone()
                    owned = made or bool(
                        old and old[1] and json.loads(old[0])["adapter_id"] == a
                    )
                    self.db.execute(
                        "INSERT INTO routes VALUES(?,?,?,?,?) ON CONFLICT(sid) DO UPDATE SET body=excluded.body,address=excluded.address,owned=excluded.owned",
                        (sid, lease["device_key"], json.dumps(data), address, owned),
                    )
                    self.book.finish(rid, "succeeded", speaker_id=sid, route_id=route)
                saved = True
                self.emit("speaker.added", data)
                if data["keep_connected"]:
                    self.speakers[sid] = {"connection": "connected"}
        except (Exception, asyncio.CancelledError) as exc:
            if not saved:
                code = (
                    exc.code
                    if isinstance(exc, Fault)
                    else "timeout"
                    if isinstance(exc, TimeoutError)
                    else "pairing_rejected"
                )
                print(f"Pairing {address[-5:]} failed: {code}", flush=True)
                with self.db:
                    self.book.finish(
                        rid,
                        "cancelled"
                        if isinstance(exc, asyncio.CancelledError)
                        else "failed",
                        code,
                    )
                quarantined = self.db.execute(
                    "SELECT 1 FROM radio_pending WHERE lid=? AND boot IN (?, '')",
                    (lid, self.boot),
                ).fetchone()
                if made and not quarantined and not self._is_bond_shared(a, address):
                    try:
                        with self.pending(lid):
                            await self.radio.remove(a, address)
                    except Fault as cleanup:
                        if cleanup.code not in ("bond_missing", "shared_device"):
                            with self.db:
                                self.book.finish(rid, "failed", "bond_cleanup_failed")
                    except Exception:
                        with self.db:
                            self.book.finish(rid, "failed", "bond_cleanup_failed")
        finally:
            self.work.pop(lid, None)
            self.release(lease)

    async def edit(self, sid: str, match: str | None, b: dict) -> dict:
        current = self.speaker(sid)
        require(match == current["route_id"], "route_mismatch", 412)
        require(
            not any(
                x["device_key"] == current["device_key"] and x["purpose"] == "pair"
                for x in self.book.live()
            ),
            "busy",
            409,
        )
        revision = integer(b["name_revision"])
        display = alias(b["display_name"])
        keep = (
            b["keep_connected"]
            if "keep_connected" in b
            else current.get("keep_connected", False)
        )
        require(type(keep) is bool and not (keep and current.get("output_type")))
        if (
            revision == current["name_revision"]
            and display == current["display_name"]
            and keep == current.get("keep_connected", False)
        ):
            return current
        require(revision > current["name_revision"], "stale_revision", 409)
        base = lookup(self.db, "SELECT body FROM routes WHERE sid=?", sid)
        assert base
        base.update(
            display_name=display,
            name=display or base["device_name"],
            name_revision=revision,
            keep_connected=keep,
        )
        with self.db:
            self.db.execute(
                "UPDATE routes SET body=? WHERE sid=?", (json.dumps(base), sid)
            )
        a = current["adapter_id"]
        if (
            current.get("keep_connected")
            and not keep
            and not self.maintenance
            and a not in self.removing | self.local
            and not any(
                x["adapter_id"] == a or x["device_key"] == current["device_key"]
                for x in self.book.live()
            )
        ):
            row = self.db.execute(
                "SELECT address FROM routes WHERE sid=?", (sid,)
            ).fetchone()
            if row:
                self.removing.add(a)
                try:
                    with suppress(Fault, TimeoutError):
                        async with asyncio.timeout(12):
                            if await self.radio.disconnect(a, row[0]):
                                self.speakers.get(sid, {}).pop("connection", None)
                finally:
                    self.removing.discard(a)
            if not lookup(self.db, "SELECT body FROM routes WHERE sid=?", sid):
                return base
        self.emit("speaker.updated", self.speaker(sid))
        return self.speaker(sid)

    async def delete(self, sid: str, match: str | None, unpair: bool) -> dict:
        previous = lookup(
            self.db,
            "SELECT result FROM removed WHERE sid=? AND route=?",
            uuid(sid),
            match,
        )
        if previous:
            return previous
        s = self.speaker(sid)
        require(s["route_id"] == match, "route_mismatch", 412)
        a = s["adapter_id"]
        require(
            not self.maintenance
            and a not in self.removing | self.local
            and not any(x["device_key"] == s["device_key"] for x in self.book.live()),
            "busy",
            409,
        )
        address, owned = self.db.execute(
            "SELECT address,owned FROM routes WHERE sid=?", (sid,)
        ).fetchone()
        shared = self._is_bond_shared(a, address)
        result = {
            "unpair_status": "not_requested"
            if not unpair
            else "shared_preserved"
            if shared
            else "unknown"
            if owned
            else "not_owned"
        }
        with self.db:
            self.db.execute(
                "INSERT INTO removed VALUES(?,?,?)", (match, sid, json.dumps(result))
            )
            self.db.execute("DELETE FROM routes WHERE sid=?", (sid,))
        self.speakers.pop(sid, None)
        self.last_errors.pop(sid, None)
        self.reported_errors.pop(sid, None)
        self._sync_avrcp_playback(a)
        self.emit("speaker.removed", {"speaker_id": sid, "route_id": match})
        if unpair and owned and not shared:
            self.removing.add(a)
            try:
                if self._is_bond_shared(a, address):
                    result["unpair_status"] = "shared_preserved"
                else:
                    await self.radio.remove(a, address)
                    result["unpair_status"] = "succeeded"
            except Fault as exc:
                result["unpair_status"] = (
                    "shared_preserved" if exc.code == "shared_device" else "failed"
                )
            except Exception:
                result["unpair_status"] = "failed"
            finally:
                self.removing.discard(a)
            with self.db:
                self.db.execute(
                    "UPDATE removed SET result=? WHERE route=?",
                    (json.dumps(result), match),
                )
        if self.sendspin is not None:
            on_removed = getattr(self.sendspin, "on_speaker_removed", None)
            if callable(on_removed):
                await on_removed(sid, match)
        return result

    def _is_bond_shared(self, adapter: str, address: str) -> bool:
        return bool(
            (self.ble_shared and self.ble_shared(adapter, address))
            or (self.bond_shared and self.bond_shared(adapter, address))
        )

    def finite_valid(
        self,
        proof: dict,
        device: dict,
        *,
        output_ready: bool = False,
        expected_seq: int | None = None,
    ) -> bool:
        """A proof is valid only for the sole, unchanged playback lease and device."""
        lid = proof.get("lease_id")
        if not isinstance(lid, str):
            return False
        hold = self.finite_holds.get(lid)
        if not hold or not self.book.valid(lid) or not self.finite_device_valid:
            return False
        lease = self.book.get(lid)
        op = self.operation(lid)
        seq = hold["command_seq"] if expected_seq is None else expected_seq
        live = [
            entry
            for entry in self.book.live()
            if entry["adapter_id"] == lease["adapter_id"]
        ]
        return bool(
            not self.maintenance
            and len(live) == 1
            and live[0]["lease_id"] == lid
            and proof.get("generation") == lease["generation"] == hold["generation"]
            and proof.get("command_seq") == hold["command_seq"]
            and op
            and op[1] == seq
            and device.get("device_id") == hold["device_id"]
            and device.get("connection_epoch") == hold["connection_epoch"]
            and device.get("device_key") == lease["device_key"]
            and self.playing.get(lid) == hold["track_id"]
            and self.finite_device_valid(
                lease,
                hold["device_id"],
                hold["connection_epoch"],
                output_ready=output_ready,
            )
        )

    def finite_capture_admit(self, proof: dict, device: dict) -> bool:
        lid = proof.get("lease_id")
        hold = self.finite_holds.get(lid) if isinstance(lid, str) else None
        return bool(
            hold and "capture_session" not in hold and self.finite_valid(proof, device)
        )

    def finite_capture_created(self, proof: dict, session_id: str) -> None:
        lid = proof.get("lease_id")
        hold = self.finite_holds.get(lid) if isinstance(lid, str) else None
        if hold and hold["command_seq"] == proof.get("command_seq"):
            hold["capture_session"] = session_id
            hold["capture_stopped"] = False

    def finite_capture_finalized(
        self, proof: dict, session_id: str, reason: str
    ) -> None:
        lid = proof.get("lease_id")
        hold = self.finite_holds.get(lid) if isinstance(lid, str) else None
        if (
            hold
            and hold["command_seq"] == proof.get("command_seq")
            and hold.get("capture_session") == session_id
        ):
            hold["capture_stopped"] = reason in (
                "stopped",
                "ended",
                "client_disconnected",
            )

    def revoke_finite(self, lid: str) -> None:
        hold = self.finite_holds.pop(lid, None)
        if hold and self.finite_revoke:
            self.finite_revoke(hold["device_id"])
        audio = self.runtime.audio
        if hold and audio and hasattr(audio, "suspended_finite"):
            audio.suspended_finite.pop(hold["speaker_id"], None)

    def _validate_volume(self, lease: dict, args: dict) -> None:
        require(isinstance(args, dict))
        axis = args.get("volume_axis", "mpv")
        require(axis in ("mpv", "device"))
        if axis == "device":
            require(
                isinstance(args.get("connection_epoch"), str)
                and bool(args["connection_epoch"])
            )
            require(
                self.set_device_volume is not None
                and not lease["adapter_id"].startswith("pw-"),
                "volume_axis_locked",
                409,
            )
        require(type(args.get("volume")) in (float, int) and 0 <= args["volume"] <= 1)

    def command(self, sid: str, b: dict) -> dict:
        rid = uuid(b["request_id"])
        fp = signature({"speaker": sid, "command": b})
        if self.book.request(rid, fp):
            return {"request_id": rid}
        lease = self.book.active(b, "playback")
        lid = lease["lease_id"]
        require(lease["speaker_id"] == sid, "route_mismatch", 412)
        s = self.speaker(sid)
        require(s["route_id"] == lease["route_id"], "route_mismatch", 412)
        op = self.operation(lid)
        seq = integer(b["command_seq"])
        require(not op or seq > op[1], "stale_command", 409)
        cmd = b["command"]
        args = b["args"]
        if lease.get("source") == "sendspin":
            if cmd not in ("stop", "disconnect", "switch_to", "volume_set", "mute_set"):
                raise Fault("source_mismatch", 409)
            if cmd == "volume_set":
                self._validate_volume(lease, args)
            if cmd == "mute_set":
                require(type(args.get("muted")) is bool)
            if cmd == "switch_to":
                require(args["expected_active_id"] == sid, "busy", 409)
            address = self.db.execute(
                "SELECT address FROM routes WHERE sid=?", (sid,)
            ).fetchone()[0]
            with self.db:
                self.book.record(rid, fp, "command", lid)
                self.db.execute(
                    "INSERT OR REPLACE INTO operations VALUES(?,?,?,?)",
                    (lid, address, seq, rid),
                )
            if cmd in ("stop", "disconnect", "switch_to"):
                if cmd in ("disconnect", "switch_to"):
                    self.disconnecting.add(lid)
                self.stopping[lid] = (b, sid)
                self.release(lease)
                return {"request_id": rid}
            assert self.sendspin is not None
            task = asyncio.create_task(self._sendspin_command(lease, b))
            self.track(lid, task, b, sid)
            return {"request_id": rid}
        require(
            isinstance(args, dict)
            and cmd
            in (
                "stop",
                "disconnect",
                "switch_to",
                "connect",
                "play_url",
                "announce",
                "sound_mode",
                "pause",
                "resume",
                "seek",
                "volume_set",
                "mute_set",
                "finite_suspend",
                "finite_finish",
            )
        )
        if cmd == "finite_suspend":
            require(
                self.finite_device_valid is not None and self.runtime.audio is not None,
                "unsupported_feature",
                409,
            )
            assert self.finite_device_valid is not None
            did = uuid(args.get("device_id"))
            epoch = args.get("connection_epoch")
            require(isinstance(epoch, str) and bool(epoch))
            require(type(args.get("resume_after")) is bool)
            expected_seq = integer(args.get("expected_command_seq"))
            expected_track = uuid(args.get("play_request_id"))
            require(
                op is not None
                and op[1] == expected_seq
                and self.playing.get(lid) == expected_track,
                "stale_command",
                409,
            )
            require(
                self.speaker(sid).get("playback") == "paused",
                "pause_not_confirmed",
                409,
            )
            require(
                self.finite_device_valid(lease, did, epoch, output_ready=True),
                "route_mismatch",
                412,
            )
            require(lid not in self.finite_holds, "busy", 409)
        if cmd == "finite_finish":
            hold = self.finite_holds.get(lid)
            require(hold is not None, "invalid_state", 409)
            assert hold is not None
            integer(args.get("suspend_seq"))
            proof = {
                "lease_id": lid,
                "generation": lease["generation"],
                "command_seq": args.get("suspend_seq"),
            }
            device = {
                "device_id": hold["device_id"],
                "connection_epoch": hold["connection_epoch"],
                "device_key": lease["device_key"],
            }
            require(hold.get("capture_stopped") is True, "invalid_state", 409)
            require(
                args.get("resume") is hold.get("resume_after"), "invalid_state", 409
            )
            require(
                self.finite_valid(proof, device, output_ready=True),
                "route_mismatch",
                412,
            )
            require(
                isinstance(args.get("url"), str) and type(args.get("resume")) is bool
            )
        if cmd == "switch_to":
            require(args["expected_active_id"] == sid, "busy", 409)
        if cmd == "seek":
            position = args["position"]
            require(type(position) in (float, int) and 0 <= position)
        if cmd == "volume_set":
            self._validate_volume(lease, args)
        if cmd == "mute_set":
            require(type(args["muted"]) is bool)
        if cmd in ("play_url", "announce"):
            require(isinstance(args["url"], str))
        if cmd in ("play_url", "announce", "finite_finish"):
            if "announcement_volume" in args:
                level = args["announcement_volume"]
                require(type(level) in (int, float) and 0 <= level <= 1)
        if cmd == "announce":
            require(args.get("mode", "pause") in ("pause", "duck"))
            ratio = args.get("duck_ratio", 0.2)
            fade = args.get("fade_ms", 300)
            require(type(ratio) in (int, float) and 0 <= ratio <= 1)
            require(type(fade) is int and 0 <= fade <= 2000)
        if cmd in ("play_url", "sound_mode"):
            mode = args.get("sound_mode", "Flat" if cmd == "play_url" else None)
            require(isinstance(mode, str) and mode in FILTERS)
        if cmd == "play_url":
            require(
                "retain_finite_source" not in args
                and "resume_paused_position" not in args
            )
            finite = args.get("finite_headset", False)
            require(type(finite) is bool)
            if finite:
                require(
                    self.finite_device_for_lease is not None, "unsupported_feature", 409
                )
            if lid in self.device_volume_leases and "volume" in args:
                require(args["volume"] == s["volume"], "volume_axis_locked", 409)
            options = WIRED if lease["adapter_id"].startswith("pw-") else CODECS
            require(args.get("output_preference", "auto") in ("auto", *options))
            require(type(args.get("hold_at_end", False)) is bool)
            volume = args.get("volume", 0)
            require(type(volume) in (float, int) and 0 <= volume <= 1)
            require(type(args.get("muted", False)) is bool)
        address = self.db.execute(
            "SELECT address FROM routes WHERE sid=?", (sid,)
        ).fetchone()[0]
        with self.db:
            self.book.record(rid, fp, "command", lid)
            self.db.execute(
                "INSERT OR REPLACE INTO operations VALUES(?,?,?,?)",
                (lid, address, seq, rid),
            )
        if lid in self.finite_holds and cmd != "finite_finish":
            self.revoke_finite(lid)
        if cmd in ("stop", "disconnect", "switch_to"):
            if cmd in ("disconnect", "switch_to"):
                self.disconnecting.add(lid)
            self.stopping[lid] = (b, sid)
            self.release(lease)
        else:
            if cmd == "play_url":
                self.hold.discard(lid)
                if args.get("hold_at_end"):
                    self.hold.add(lid)
                self.playing[lid] = rid
                for task in self.tasks.get(lid, set()):
                    if not task.cancelling():
                        task.cancel()
            if cmd in ("volume_set", "mute_set", "pause", "resume"):
                # Also cancel speech queued behind another slow command.
                for pending in self.announcements.get(lid, set()):
                    if not pending.cancelling():
                        pending.cancel()
            task = asyncio.create_task(self.serial(lease, address, b))
            if cmd in ("announce", "finite_finish"):
                announcements = self.announcements.setdefault(lid, set())
                announcements.add(task)
                task.add_done_callback(announcements.discard)
            self.track(lid, task, b, sid)
        return {"request_id": rid}

    def finish_command(self, b: dict, sid: str, code: str | None) -> None:
        if code:
            print(f"Command {b['command']} failed: {code}", flush=True)
        with self.db:
            self.book.finish(
                b["request_id"],
                "cancelled"
                if code == "cancelled"
                else "failed"
                if code
                else "succeeded",
                code,
            )
        self.emit(
            "command.finished",
            dict(
                speaker_id=sid,
                error_code=code,
                **{
                    k: b[k]
                    for k in ("request_id", "lease_id", "generation", "command_seq")
                },
            ),
        )

    async def _sendspin_command(self, lease: dict, b: dict) -> None:
        lid = lease["lease_id"]
        sid = lease["speaker_id"]
        cmd = b["command"]
        args = b["args"]
        try:
            assert self.sendspin is not None
            if cmd == "volume_set":
                setter = getattr(self.sendspin, "set_volume", None)
                assert callable(setter)
                changes = await setter(lease, args)
            else:
                setter = getattr(self.sendspin, "set_mute", None)
                assert callable(setter)
                changes = await setter(lease, args)
            if self.book.valid(lid):
                state = self.speakers.setdefault(sid, {})
                state.update(
                    {
                        k: v
                        for k, v in changes.items()
                        if k in ("volume", "muted", "playback")
                    }
                )
                state.update(
                    connection="connected",
                    lease_id=lid,
                    generation=lease["generation"],
                    command_seq=b["command_seq"],
                )
                self.emit("speaker.updated", self.speaker(sid))
            self.finish_command(b, sid, None)
        except asyncio.CancelledError:
            self.finish_command(b, sid, "cancelled")
        except Fault as exc:
            self.finish_command(b, sid, exc.code)
        except Exception:
            self.finish_command(b, sid, "playback_failed")

    async def serial(self, lease: dict, address: str, b: dict) -> None:
        async with self.locks.setdefault(lease["lease_id"], asyncio.Lock()):
            await self.execute(lease, address, b)

    def observe(self, lease: dict, rid: str, changes: dict) -> None:
        """Reports from an earlier track or a closing lease change nothing."""
        lid = lease["lease_id"]
        sid = lease["speaker_id"]
        if not self.book.valid(lid) or self.playing.get(lid) != rid:
            return
        if changes.get("ended"):
            task = asyncio.create_task(self.finish_playback(lease, rid, changes))
            self.endings.add(task)
            task.add_done_callback(self.endings.discard)
            return
        self.speakers.setdefault(sid, {}).update(
            {k: v for k, v in changes.items() if k in ("volume", "muted", "playback")}
        )
        self.emit("speaker.updated", self.speaker(sid))

    async def finish_playback(self, lease: dict, rid: str, changes: dict) -> None:
        lid = lease["lease_id"]
        sid = lease["speaker_id"]
        lock = self.locks.get(lid)
        if not lock:
            return
        # Let the play command publish its own result first.
        async with lock:
            if self.playing.get(lid) != rid or not self.book.valid(lid):
                return
            self.speakers.setdefault(sid, {}).update(
                playback="idle", error_code=changes["error_code"]
            )
            if lid in self.hold and changes["error_code"] is None:
                self.speakers[sid]["completed_request_id"] = rid
                self.emit("speaker.updated", self.speaker(sid))

                def expire() -> None:
                    if self.playing.get(lid) == rid and self.book.valid(lid):
                        self.release(lease)

                asyncio.get_running_loop().call_later(15, expire)
                return
            self.emit("speaker.updated", self.speaker(sid))
            self.release(lease)

    async def execute(self, lease: dict, address: str, b: dict) -> None:
        lid = lease["lease_id"]
        sid = lease["speaker_id"]
        a = lease["adapter_id"]
        cmd = b["command"]
        args = b["args"]

        def valid() -> bool:
            return self.book.valid(lid) and a in self.scans.available()

        def current() -> dict:
            return {
                "connection": "connected",
                "lease_id": lid,
                "generation": lease["generation"],
                "command_seq": b["command_seq"],
            }

        try:
            if cmd in ("play_url", "announce", "finite_finish"):
                # Reject before the radio is touched.
                session = self.runtime.store.session()
                allowed(args["url"], session.origins if session else [])
            await self.yield_scan(a)
            require(valid(), "lease_expired", 409)
            audio = self.runtime.audio
            if cmd != "connect" and not audio:
                raise Fault("sink_missing")
            if a.startswith("pw-"):
                require(self.linked(a, address), "sink_missing")
                self.speakers.setdefault(sid, {})["connection"] = "connected"
            elif cmd in ("connect", "play_url") and (
                self.speaker(sid).get("lease_id") != lid
                or self.speakers.get(sid, {}).get("connection") != "connected"
            ):
                self.speakers.get(sid, {}).pop("connection", None)
                deadline = self.runtime.clock() + 20
                self.connect_deadline[lid] = deadline
                async with asyncio.timeout(20):
                    try:
                        with self.pending(lid):
                            await self.radio.connect(a, address, valid)
                    except Fault as err:
                        if err.code != "disconnected":
                            raise
                        freed = False
                        for other_sid, other_body, other_addr in self.db.execute(
                            "SELECT sid, body, address FROM routes WHERE sid != ?",
                            (sid,),
                        ).fetchall():
                            remaining = deadline - self.runtime.clock()
                            if remaining <= 0.5:
                                break
                            other = json.loads(other_body)
                            if (
                                other.get("adapter_id") == a
                                and self.speakers.get(other_sid, {}).get("connection")
                                == "connected"
                            ):
                                with suppress(Exception):
                                    async with asyncio.timeout(min(12, remaining)):
                                        if await self.radio.disconnect(a, other_addr):
                                            freed = True
                                            self.speakers.get(other_sid, {}).pop(
                                                "connection", None
                                            )
                                            if lookup(
                                                self.db,
                                                "SELECT body FROM routes WHERE sid=?",
                                                other_sid,
                                            ):
                                                self.emit(
                                                    "speaker.updated",
                                                    self.speaker(other_sid),
                                                )
                        remaining = deadline - self.runtime.clock()
                        if not freed or remaining <= 0.5:
                            raise err
                        require(valid(), "lease_expired", 409)
                        with self.pending(lid):
                            await self.radio.connect(a, address, valid)
                if self.runtime.clock() >= self.connect_deadline.pop(lid):
                    raise TimeoutError
                require(valid(), "lease_expired", 409)
                self.speakers.setdefault(sid, {})["connection"] = "connected"
            state = self.speakers.setdefault(sid, {})
            if cmd == "finite_suspend":
                assert audio and self.finite_device_valid
                device_valid = self.finite_device_valid
                assert device_valid is not None
                did, epoch = args["device_id"], args["connection_epoch"]
                track_id = self.playing.get(lid)

                def suspend_valid() -> bool:
                    op = self.operation(lid)
                    return bool(
                        valid()
                        and op
                        and op[1] == b["command_seq"]
                        and op[2] == b["request_id"]
                        and self.playing.get(lid) == track_id
                        and track_id
                        and len(
                            [
                                entry
                                for entry in self.book.live()
                                if entry["adapter_id"] == a
                            ]
                        )
                        == 1
                        and device_valid(lease, did, epoch, output_ready=True)
                    )

                require(suspend_valid(), "route_mismatch", 412)
                await audio.suspend_finite(sid, suspend_valid)
                require(suspend_valid(), "route_mismatch", 412)
                self.finite_holds[lid] = {
                    "lease_id": lid,
                    "generation": lease["generation"],
                    "command_seq": b["command_seq"],
                    "device_id": did,
                    "connection_epoch": epoch,
                    "device_key": lease["device_key"],
                    "speaker_id": sid,
                    "track_id": track_id,
                    "resume_after": args["resume_after"],
                }
            elif cmd == "finite_finish":
                assert audio
                hold = self.finite_holds.get(lid)
                require(hold is not None, "invalid_state", 409)
                assert hold is not None
                proof = {
                    "lease_id": lid,
                    "generation": lease["generation"],
                    "command_seq": args["suspend_seq"],
                }
                device = {
                    "device_id": hold["device_id"],
                    "connection_epoch": hold["connection_epoch"],
                    "device_key": lease["device_key"],
                }

                def finish_valid() -> bool:
                    op = self.operation(lid)
                    return bool(
                        op
                        and op[2] == b["request_id"]
                        and self.finite_valid(
                            proof,
                            device,
                            output_ready=True,
                            expected_seq=b["command_seq"],
                        )
                    )

                require(finish_valid(), "route_mismatch", 412)
                await audio.restore_finite(
                    sid,
                    a,
                    address,
                    finish_valid,
                    lambda changes: self.observe(lease, hold["track_id"], changes),
                )
                require(finish_valid(), "route_mismatch", 412)
                changes = await audio.command(
                    sid,
                    a,
                    address,
                    "announce",
                    {k: args[k] for k in ("url", "announcement_volume") if k in args},
                    finish_valid,
                    lambda changes: self.observe(lease, hold["track_id"], changes),
                )
                require(finish_valid(), "route_mismatch", 412)
                if args["resume"]:
                    changes = await audio.command(
                        sid,
                        a,
                        address,
                        "resume",
                        {},
                        finish_valid,
                        lambda changes: self.observe(lease, hold["track_id"], changes),
                    )
                    require(finish_valid(), "route_mismatch", 412)
                state.update(
                    {
                        k: v
                        for k, v in changes.items()
                        if k in ("volume", "muted", "playback")
                    }
                )
                self.finite_holds.pop(lid, None)
            elif cmd == "volume_set" and args.get("volume_axis") == "device":
                # Leave MPV gain and mute untouched. Only the explicit target changes.
                require(self.set_device_volume is not None, "volume_axis_locked", 409)
                assert self.set_device_volume is not None

                track = self.playing.get(lid)
                gain = state.get("volume"), state.get("muted")

                def current_track() -> bool:
                    return (
                        valid()
                        and track is not None
                        and self.playing.get(lid) == track
                        and (state.get("volume"), state.get("muted")) == gain
                        and state.get("playback") in ("playing", "paused")
                        and state.get("lease_id") == lid
                        and state.get("connection") == "connected"
                    )

                require(current_track(), "volume_axis_locked", 409)
                await self.set_device_volume(lease, address, args, current_track)
                self.device_volume_leases.add(lid)
            elif cmd == "volume_set" and lid in self.device_volume_leases:
                # Hand control back at the observed MPV level, without a gain write.
                require(
                    args["volume"] == self.speaker(sid)["volume"],
                    "volume_axis_locked",
                    409,
                )
                self.device_volume_leases.discard(lid)
                if self.mark_mpv_volume:
                    self.mark_mpv_volume(a, address)
            elif cmd != "connect":
                assert audio
                require(valid(), "lease_expired", 409)
                if cmd == "play_url":
                    before = self.speaker(sid)
                    if lid in self.device_volume_leases:
                        require(
                            args.get("volume", before["volume"]) == before["volume"],
                            "volume_axis_locked",
                            409,
                        )
                    args = {
                        "volume": before["volume"],
                        "muted": before["muted"],
                        **args,
                    }
                    if (
                        args.pop("finite_headset", False)
                        and self.finite_device_for_lease
                        and self.finite_device_for_lease(lease)
                    ):
                        args["retain_finite_source"] = True
                    state.pop("completed_request_id", None)
                    state.update(current(), playback="buffering", error_code=None)
                    self.emit("speaker.updated", self.speaker(sid))
                changes = await audio.command(
                    sid,
                    a,
                    address,
                    cmd,
                    args,
                    valid,
                    lambda changes: self.observe(lease, b["request_id"], changes),
                )
                require(valid(), "lease_expired", 409)
                state.update(
                    {
                        k: v
                        for k, v in changes.items()
                        if k in ("volume", "muted", "playback")
                    }
                )
                if cmd in ("play_url", "volume_set") and self.mark_mpv_volume:
                    self.device_volume_leases.discard(lid)
                    self.mark_mpv_volume(a, address)
            state.update(current())
            self.emit("speaker.updated", self.speaker(sid))
            self.finish_command(b, sid, None)
        except asyncio.CancelledError:
            expired = self.runtime.clock() >= self.connect_deadline.get(
                lid, float("inf")
            )
            if expired:
                self.speakers.setdefault(sid, {}).update(error_code="timeout")
            self.finish_command(b, sid, "timeout" if expired else "cancelled")
        except Exception as exc:
            code = (
                exc.code
                if isinstance(exc, Fault)
                else "timeout"
                if isinstance(exc, TimeoutError)
                else "playback_failed"
            )
            op = self.operation(lid)
            if cmd in ("finite_suspend", "finite_finish") and (
                not op or op[2] != b["request_id"]
            ):
                self.finish_command(b, sid, "cancelled")
                return
            if (
                (
                    (
                        cmd == "announce"
                        and sid not in getattr(self.runtime.audio, "overlays", {})
                    )
                    or (
                        cmd == "finite_suspend"
                        and sid in getattr(self.runtime.audio, "active", {})
                    )
                    or (
                        cmd == "volume_set"
                        and (
                            args.get("volume_axis") == "device"
                            or code == "volume_axis_locked"
                        )
                    )
                    or (cmd == "seek" and code in ("seek_range", "seek_failed"))
                )
                and valid()
                and sid in self.speakers
            ):
                # A failed announcement or move need not end the original track.
                self.speakers[sid].update(current())
                self.emit("speaker.updated", self.speaker(sid))
                self.finish_command(b, sid, code)
                return
            # The watcher may release an overdue connect before it settles here.
            overdue = self.runtime.clock() >= self.connect_deadline.get(
                lid, float("inf")
            )
            if overdue or self.book.valid(lid):
                self.speakers.setdefault(sid, {}).update(
                    playback="idle", error_code=code
                )
            self.finish_command(b, sid, code)
            self.release(lease)
        finally:
            self.connect_deadline.pop(lid, None)
            if self.work.get(lid) is asyncio.current_task():
                self.work.pop(lid, None)
