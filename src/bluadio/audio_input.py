"""Single-owner ephemeral microphone capture sessions (S-D7, S-D8).

All session tokens and PCM frames remain strictly in memory for the active
stream owner only. Nothing is persisted to SQLite or written to logs.
"""

import asyncio
import secrets
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from uuid import uuid4

from aiohttp import WSMsgType, web

from .audio_capture import (
    CAPTURE_QUEUE_FRAMES,
    DEFAULT_MAX_DURATION_S,
    EXIT_TIMEOUT_S,
    MAX_DURATION_CAP_S,
    MIN_DURATION_S,
    PCM_CHANNELS,
    PCM_FORMAT,
    PCM_FRAME_BYTES,
    PCM_FRAME_MS,
    PCM_SAMPLE_RATE,
    UNCLAIMED_TIMEOUT_S,
)
from .ledger import Fault, require
from .runtime import AudioCaptureBackend, CaptureStream

STREAM_TOKEN_HEADER = "X-Bluadio-Stream-Token"


@dataclass
class _CaptureSession:
    session_id: str
    device_id: str
    adapter_id: str
    address: str
    connection_epoch: str
    stream_token: str
    max_duration_s: float
    unclaimed_deadline: float
    deadline: float | None = None
    state: str = "waiting"  # waiting | capturing | stopped
    stream: CaptureStream | None = None
    ws: web.WebSocketResponse | None = None
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    done_event: asyncio.Event = field(default_factory=asyncio.Event)
    stop_reason: str | None = None
    stopped_emitted: bool = False
    error_code: str | None = None


class AudioInputManager:
    """Manages ephemeral single-owner HFP/HSP capture sessions and immediate release."""

    def __init__(
        self,
        clock: Callable[[], float],
        emit_event: Callable[[str, str, dict], None],
        backend: AudioCaptureBackend | None = None,
        on_stream_started: Callable[[str, str], None] | None = None,
        on_session_finalized: Callable[[str, str, str], None] | None = None,
    ) -> None:
        self.clock = clock
        self._emit_event = emit_event
        self.backend = backend
        self.on_stream_started = on_stream_started
        self.on_session_finalized = on_session_finalized
        self._sessions: dict[str, _CaptureSession] = {}
        self._by_device: dict[str, str] = {}
        self._by_adapter: dict[str, str] = {}
        self._wake_task: asyncio.Task | None = None
        self._wake_deadline: float | None = None

    def active_device_ids(self) -> set[str]:
        return set(self._by_device)

    def active_adapter_ids(self) -> set[str]:
        return set(self._by_adapter)

    def device_status(self, device_id: str) -> dict:
        sid = self._by_device.get(device_id)
        if sid is None:
            return {
                "state": "idle",
                "session_id": None,
                "sample_rate": PCM_SAMPLE_RATE,
                "channels": PCM_CHANNELS,
                "format": PCM_FORMAT,
                "frame_ms": PCM_FRAME_MS,
                "frame_bytes": PCM_FRAME_BYTES,
                "max_duration_s": DEFAULT_MAX_DURATION_S,
            }
        sess = self._sessions.get(sid)
        return {
            "state": sess.state if sess is not None else "idle",
            "session_id": sid if sess is not None else None,
            "sample_rate": PCM_SAMPLE_RATE,
            "channels": PCM_CHANNELS,
            "format": PCM_FORMAT,
            "frame_ms": PCM_FRAME_MS,
            "frame_bytes": PCM_FRAME_BYTES,
            "max_duration_s": (
                sess.max_duration_s if sess is not None else DEFAULT_MAX_DURATION_S
            ),
        }

    def _next_deadline(self) -> float | None:
        earliest: float | None = None
        for sess in self._sessions.values():
            if sess.stop_event.is_set() or sess.state == "stopped":
                continue
            dl = sess.unclaimed_deadline if sess.state == "waiting" else sess.deadline
            if dl is not None:
                earliest = dl if earliest is None else min(earliest, dl)
        return earliest

    def _schedule_wake(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        deadline = self._next_deadline()
        current = asyncio.current_task()
        if (
            self._wake_task is not None
            and not self._wake_task.done()
            and self._wake_task is not current
            and self._wake_deadline == deadline
        ):
            return
        if (
            self._wake_task is not None
            and self._wake_task is not current
            and not self._wake_task.done()
        ):
            self._wake_task.cancel()
        self._wake_deadline = deadline
        if deadline is None:
            self._wake_task = None
            return
        delay = max(0.0, deadline - self.clock())

        async def _wake() -> None:
            try:
                await asyncio.sleep(delay)
                self.tick()
            except asyncio.CancelledError:
                return

        self._wake_task = loop.create_task(_wake())

    def _emit_error(self, sess: _CaptureSession, code: str) -> None:
        sess.error_code = code
        self._emit_event(
            sess.device_id,
            "audio_input.error",
            {
                "session_id": sess.session_id,
                "error_code": code,
                "connection_epoch": sess.connection_epoch,
            },
        )

    def _finalize(self, sess: _CaptureSession, reason: str) -> None:
        if sess.stop_reason is None:
            sess.stop_reason = reason
        sess.state = "stopped"
        sess.stream_token = ""
        if self._by_device.get(sess.device_id) == sess.session_id:
            self._by_device.pop(sess.device_id, None)
        if self._by_adapter.get(sess.adapter_id) == sess.session_id:
            self._by_adapter.pop(sess.adapter_id, None)
        self._sessions.pop(sess.session_id, None)
        sess.stop_event.set()
        if not sess.stopped_emitted:
            sess.stopped_emitted = True
            self._emit_event(
                sess.device_id,
                "audio_input.stopped",
                {
                    "session_id": sess.session_id,
                    "reason": sess.stop_reason,
                    "connection_epoch": sess.connection_epoch,
                },
            )
            if self.on_session_finalized is not None:
                self.on_session_finalized(
                    sess.device_id, sess.session_id, sess.stop_reason
                )
        sess.done_event.set()
        self._schedule_wake()

    def _request_stop(
        self, sess: _CaptureSession, reason: str, *, error_code: str | None = None
    ) -> None:
        if error_code is not None and sess.error_code is None:
            self._emit_error(sess, error_code)
        if sess.stop_reason is None:
            sess.stop_reason = reason
        sess.stop_event.set()
        if sess.state == "waiting":
            # Unclaimed sessions have no running stream task; finalize immediately.
            self._finalize(sess, reason)

    @staticmethod
    def validate_duration(max_duration_s: float) -> None:
        require(
            MIN_DURATION_S <= max_duration_s <= MAX_DURATION_CAP_S,
            "invalid_argument",
            422,
        )

    async def create_session(
        self,
        *,
        device_id: str,
        adapter_id: str,
        address: str,
        connection_epoch: str,
        max_duration_s: float = DEFAULT_MAX_DURATION_S,
        is_valid: Callable[[], bool],
    ) -> dict:
        if self.backend is None:
            raise Fault(
                "source_unavailable",
                409,
                recovery="Audio input capture backend is unavailable on this host.",
            )
        self.validate_duration(max_duration_s)
        require(
            device_id not in self._by_device and adapter_id not in self._by_adapter,
            "busy",
            409,
        )
        # Reserve slot before awaiting source check to prevent concurrent double-open.
        sid = str(uuid4())
        token = secrets.token_urlsafe(24)
        now = self.clock()
        sess = _CaptureSession(
            session_id=sid,
            device_id=device_id,
            adapter_id=adapter_id,
            address=address,
            connection_epoch=connection_epoch,
            stream_token=token,
            max_duration_s=max_duration_s,
            unclaimed_deadline=now + UNCLAIMED_TIMEOUT_S,
        )
        self._sessions[sid] = sess
        self._by_device[device_id] = sid
        self._by_adapter[adapter_id] = sid
        try:
            src_info = await self.backend.has_source(adapter_id, address)
            if sess.stop_event.is_set() or self._sessions.get(sid) is not sess:
                raise Fault(sess.stop_reason or "stopped", 409)
            if not is_valid():
                raise Fault("disconnected", 409)
            if not src_info.get("available"):
                reason = src_info.get("reason") or "source_unavailable"
                raise Fault(
                    "source_unavailable",
                    409,
                    recovery=(
                        "Bluetooth adapter does not expose HFP/HSP audio gateway."
                        if reason == "gateway_unavailable"
                        else "Connect the headset HFP/HSP source profile and retry."
                    ),
                )
        except BaseException:
            # Release slot immediately without emitting spurious stopped event.
            self.abort_waiting(sid)
            raise
        self._schedule_wake()
        return {
            "session_id": sid,
            "device_id": device_id,
            "adapter_id": adapter_id,
            "status": "waiting",
            "stream_token": token,
            "sample_rate": PCM_SAMPLE_RATE,
            "channels": PCM_CHANNELS,
            "format": PCM_FORMAT,
            "frame_ms": PCM_FRAME_MS,
            "frame_bytes": PCM_FRAME_BYTES,
            "max_duration_s": max_duration_s,
            "expires_in_s": UNCLAIMED_TIMEOUT_S,
            "connection_epoch": connection_epoch,
        }

    def abort_waiting(self, session_id: str) -> None:
        """Silently drop an unreturned waiting session without emitting stopped."""
        sess = self._sessions.pop(session_id, None)
        if sess is None:
            return
        sess.stream_token = ""
        sess.stop_event.set()
        if self._by_device.get(sess.device_id) == session_id:
            self._by_device.pop(sess.device_id, None)
        if self._by_adapter.get(sess.adapter_id) == session_id:
            self._by_adapter.pop(sess.adapter_id, None)
        sess.done_event.set()
        self._schedule_wake()

    async def handle_stream(
        self,
        r: web.Request,
        session_id: str,
        *,
        authorized: Callable[[], bool],
        is_valid: Callable[[str, str], bool],
    ) -> web.StreamResponse:
        if not authorized():
            return web.json_response(
                {"error_code": "unauthorized", "retryable": False}, status=401
            )
        sess = self._sessions.get(session_id)
        if sess is None or sess.state == "stopped":
            return web.json_response(
                {"error_code": "not_found", "retryable": False}, status=404
            )
        presented = r.headers.get(STREAM_TOKEN_HEADER, "")
        if (
            not presented
            or not sess.stream_token
            or not secrets.compare_digest(presented, sess.stream_token)
        ):
            return web.json_response(
                {"error_code": "unauthorized", "retryable": False}, status=401
            )
        if sess.state != "waiting" or sess.ws is not None:
            return web.json_response(
                {"error_code": "session_in_use", "retryable": False}, status=409
            )
        if not is_valid(sess.device_id, sess.connection_epoch):
            self._finalize(sess, "disconnected")
            return web.json_response(
                {"error_code": "disconnected", "retryable": False}, status=409
            )

        # Claim session synchronously before any await so a second subscriber gets 409.
        sess.state = "capturing"
        sess.deadline = self.clock() + sess.max_duration_s
        ws = web.WebSocketResponse(heartbeat=15, timeout=2)
        sess.ws = ws
        stream: CaptureStream | None = None
        reader_task: asyncio.Task | None = None
        sender_task: asyncio.Task | None = None
        recv_task: asyncio.Task | None = None
        stop_wait: asyncio.Task | None = None
        frame_queue: deque[bytes] = deque()
        wakeup = asyncio.Event()
        close_code = 1000
        try:
            await ws.prepare(r)
            if not authorized():
                self._request_stop(sess, "unauthorized")
                close_code = 1008
                return ws
            if (
                not is_valid(sess.device_id, sess.connection_epoch)
                or sess.stop_event.is_set()
            ):
                self._request_stop(sess, sess.stop_reason or "disconnected")
                close_code = 1008
                return ws
            if self.backend is None:
                self._request_stop(sess, "source_missing", error_code="source_missing")
                close_code = 1011
                return ws

            def on_error(code: str) -> None:
                # Never emit a spurious error during normal teardown.
                if sess.stop_event.is_set():
                    return
                self._request_stop(sess, code, error_code=code)

            try:
                stream = await self.backend.open_capture(
                    sess.adapter_id,
                    sess.address,
                    valid=lambda: (
                        authorized()
                        and is_valid(sess.device_id, sess.connection_epoch)
                        and not sess.stop_event.is_set()
                    ),
                    on_error=on_error,
                )
            except Fault as exc:
                self._request_stop(sess, exc.code, error_code=exc.code)
                close_code = 1011
                return ws
            except Exception:
                self._request_stop(
                    sess, "source_unavailable", error_code="source_unavailable"
                )
                close_code = 1011
                return ws

            sess.stream = stream
            if (
                not authorized()
                or not is_valid(sess.device_id, sess.connection_epoch)
                or sess.stop_event.is_set()
            ):
                self._request_stop(sess, sess.stop_reason or "disconnected")
                close_code = 1008
                return ws

            self._schedule_wake()
            if self.on_stream_started is not None:
                self.on_stream_started(sess.device_id, sess.session_id)
            self._emit_event(
                sess.device_id,
                "audio_input.started",
                {
                    "session_id": sess.session_id,
                    "sample_rate": PCM_SAMPLE_RATE,
                    "channels": PCM_CHANNELS,
                    "format": PCM_FORMAT,
                    "frame_ms": PCM_FRAME_MS,
                    "frame_bytes": PCM_FRAME_BYTES,
                    "connection_epoch": sess.connection_epoch,
                },
            )

            async def pump_reader() -> None:
                assert stream is not None
                while not sess.stop_event.is_set():
                    frame = await stream.read_frame()
                    if frame is None:
                        self._request_stop(sess, sess.stop_reason or "ended")
                        return
                    if not authorized() or not is_valid(
                        sess.device_id, sess.connection_epoch
                    ):
                        self._request_stop(
                            sess, "unauthorized" if not authorized() else "disconnected"
                        )
                        return
                    if len(frame_queue) >= CAPTURE_QUEUE_FRAMES:
                        frame_queue.clear()
                        self._request_stop(
                            sess, "lag_exceeded", error_code="lag_exceeded"
                        )
                        return
                    frame_queue.append(frame)
                    wakeup.set()

            async def pump_sender() -> None:
                try:
                    while not sess.stop_event.is_set() and not ws.closed:
                        while frame_queue and not sess.stop_event.is_set():
                            await ws.send_bytes(frame_queue.popleft())
                        wakeup.clear()
                        if not frame_queue and not sess.stop_event.is_set():
                            await wakeup.wait()
                except (ConnectionError, RuntimeError):
                    self._request_stop(sess, "client_disconnected")

            async def watch_client() -> None:
                async for msg in ws:
                    if msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                        break
                self._request_stop(sess, "client_disconnected")

            reader_task = asyncio.create_task(pump_reader())
            sender_task = asyncio.create_task(pump_sender())
            recv_task = asyncio.create_task(watch_client())
            stop_wait = asyncio.create_task(sess.stop_event.wait())
            await asyncio.wait(
                (stop_wait, reader_task, sender_task, recv_task),
                return_when=asyncio.FIRST_COMPLETED,
            )
            return ws
        finally:
            frame_queue.clear()
            wakeup.set()
            for task in (reader_task, sender_task, recv_task, stop_wait):
                if task is not None and not task.done():
                    task.cancel()
            pending = [
                t
                for t in (reader_task, sender_task, recv_task, stop_wait)
                if t is not None
            ]
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            if stream is not None:
                with suppress(Exception):
                    await stream.close()
            sess.stream = None
            sess.ws = None
            # Release device/adapter ownership and emit stopped BEFORE waiting on ws.close()
            # so a stalled client cannot delay S-D8 resource release.
            self._finalize(sess, sess.stop_reason or "stopped")
            with suppress(Exception):
                if not ws.closed:
                    await ws.close(code=close_code)

    async def stop_session(self, session_id: str, *, reason: str = "stopped") -> dict:
        sess = self._sessions.get(session_id)
        if sess is None:
            return {"session_id": session_id, "status": "stopped"}
        self._request_stop(sess, reason)
        if sess.state == "capturing":
            with suppress(TimeoutError):
                await asyncio.wait_for(
                    sess.done_event.wait(), timeout=EXIT_TIMEOUT_S + 2.0
                )
        return {"session_id": session_id, "status": "stopped"}

    async def mute_session(self, session_id: str, *, muted: bool) -> dict:
        sess = self._sessions.get(session_id)
        if sess is None:
            raise Fault("not_found", 404)
        if muted:
            return await self.stop_session(session_id, reason="muted")
        return {"session_id": session_id, "status": sess.state}

    def on_device_disconnected(
        self, device_id: str, reason: str = "disconnected"
    ) -> None:
        sid = self._by_device.get(device_id)
        if sid and (sess := self._sessions.get(sid)) is not None:
            self._request_stop(sess, reason)

    def on_device_disabled(self, device_id: str) -> None:
        sid = self._by_device.get(device_id)
        if sid and (sess := self._sessions.get(sid)) is not None:
            self._request_stop(sess, "disabled")

    def on_device_removed(self, device_id: str) -> None:
        sid = self._by_device.get(device_id)
        if sid and (sess := self._sessions.get(sid)) is not None:
            self._request_stop(sess, "removed")

    def stop_all(self, reason: str = "stopped") -> None:
        for sess in list(self._sessions.values()):
            self._request_stop(sess, reason)

    async def stop_all_wait(self, reason: str = "stopped") -> None:
        sessions = list(self._sessions.values())
        for sess in sessions:
            self._request_stop(sess, reason)
        waiters = [s.done_event.wait() for s in sessions if not s.done_event.is_set()]
        if waiters:
            with suppress(TimeoutError):
                await asyncio.wait_for(
                    asyncio.gather(*waiters, return_exceptions=True),
                    timeout=EXIT_TIMEOUT_S + 2.0,
                )

    def tick(self) -> None:
        now = self.clock()
        for sess in list(self._sessions.values()):
            if sess.stop_event.is_set():
                continue
            if sess.state == "waiting" and now >= sess.unclaimed_deadline:
                self._request_stop(sess, "unclaimed_timeout")
            elif (
                sess.state == "capturing"
                and sess.deadline is not None
                and now >= sess.deadline
            ):
                self._request_stop(sess, "max_duration")
        self._schedule_wake()

    def stop(self, reason: str = "stopped") -> None:
        if self._wake_task is not None and not self._wake_task.done():
            self._wake_task.cancel()
        self._wake_task = None
        self._wake_deadline = None
        self.stop_all(reason)
