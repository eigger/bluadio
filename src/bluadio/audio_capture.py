"""Isolated PipeWire HFP/HSP microphone capture backend.

Always targets a single verified BlueZ HFP/HSP Audio/Source node and verifies
the live PipeWire link graph before releasing any PCM frame. Never falls back
to default microphones, ALSA sources, or `.monitor` nodes, and never writes
audio bytes to disk or logs.
"""

import asyncio
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from uuid import uuid4

from .graph import Graph, Source, snapshot
from .host import environment
from .ledger import Fault

PCM_SAMPLE_RATE = 16000
PCM_CHANNELS = 1
PCM_FORMAT = "pcm_s16le"
PCM_FRAME_MS = 20
PCM_FRAME_BYTES = 640
DEFAULT_MAX_DURATION_S = 30.0
MAX_DURATION_CAP_S = 30.0
MIN_DURATION_S = 1.0
UNCLAIMED_TIMEOUT_S = 10.0
CAPTURE_QUEUE_FRAMES = 25
EXIT_TIMEOUT_S = 3.0


def protected_capture_env(token: str) -> dict[str, str]:
    """Environment pinning pw-cat to a single source with no fallback or default move."""
    env = environment()
    for name in ("PIPEWIRE_NODE", "PIPEWIRE_AUTOCONNECT", "PIPEWIRE_ALSA"):
        env.pop(name, None)
    env["PIPEWIRE_PROPS"] = (
        "{ node.dont-fallback=true node.dont-reconnect=true "
        "node.dont-move=true node.follow-default-target=false "
        "state.restore-props=false state.restore-target=false "
        f'bluadio.capture="{token}" }}'
    )
    return env


def chunk_pcm_frames(buf: bytearray) -> list[bytes]:
    """Extract exact 640-byte PCM frames, leaving any trailing partial frame in buf."""
    frames: list[bytes] = []
    while len(buf) >= PCM_FRAME_BYTES:
        frames.append(bytes(buf[:PCM_FRAME_BYTES]))
        del buf[:PCM_FRAME_BYTES]
    return frames


class PipeWireCaptureStream:
    """Single-use pw-cat capture stream guarded by live PipeWire graph verification."""

    def __init__(
        self,
        process: asyncio.subprocess.Process,
        graph: Graph,
        source: Source,
        token: str,
        *,
        valid: Callable[[], bool],
        on_error: Callable[[str], None],
    ) -> None:
        self._process = process
        self._graph = graph
        self._source = source
        self._token = token
        self._valid = valid
        self._on_error = on_error
        self._buffer = bytearray()
        self._pending: deque[bytes] = deque()
        self._verified = asyncio.Event()
        self._closed = False
        self._error: str | None = None
        self._monitor_task = asyncio.create_task(self._monitor())

    def _on_graph_change(self) -> None:
        if self._closed:
            return
        if not self._valid():
            self._fail("disconnected")
            return
        if not self._graph.source_present(self._source):
            self._fail("source_missing")
            return
        try:
            linked = self._graph.source_linked(self._token, self._source)
        except Fault:
            self._fail("source_missing")
            return
        if linked:
            self._verified.set()
        elif self._verified.is_set():
            self._fail("source_missing")

    def _fail(self, code: str) -> None:
        if self._closed or self._error is not None:
            return
        self._error = code
        self._buffer.clear()
        self._pending.clear()
        self._verified.set()
        if self._process.returncode is None:
            with suppress(ProcessLookupError):
                self._process.kill()
        self._on_error(code)

    async def _monitor(self) -> None:
        try:
            await self._graph.monitor(self._on_graph_change)
        except asyncio.CancelledError:
            raise
        except Exception:
            if not self._closed:
                self._fail("source_missing")

    async def read_frame(self) -> bytes | None:
        if self._closed or self._error is not None:
            return None
        if not self._verified.is_set():
            ver_task = asyncio.create_task(self._verified.wait())
            exit_task = asyncio.create_task(self._process.wait())
            try:
                done, pending = await asyncio.wait(
                    (ver_task, exit_task),
                    timeout=5,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for t in pending:
                    t.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                if not done:
                    self._fail("source_missing")
                    return None
                if exit_task in done and not self._verified.is_set():
                    self._fail("source_missing")
                    return None
            finally:
                for t in (ver_task, exit_task):
                    if not t.done():
                        t.cancel()
        if self._closed or self._error is not None or not self._valid():
            return None
        if self._pending:
            return self._pending.popleft()
        assert self._process.stdout is not None
        while not self._closed and self._error is None:
            extracted = chunk_pcm_frames(self._buffer)
            if extracted:
                self._pending.extend(extracted)
                return self._pending.popleft()
            chunk = await self._process.stdout.read(4096)
            if not chunk:
                return None
            if not self._valid():
                self._fail("disconnected")
                return None
            self._buffer.extend(chunk)
        return None

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._buffer.clear()
        self._pending.clear()
        self._verified.set()
        if not self._monitor_task.done():
            self._monitor_task.cancel()
            await asyncio.gather(self._monitor_task, return_exceptions=True)
        if self._process.returncode is None:
            with suppress(ProcessLookupError):
                self._process.kill()
            with suppress(TimeoutError, ProcessLookupError):
                await asyncio.wait_for(self._process.wait(), timeout=EXIT_TIMEOUT_S)


class PipeWireCaptureBackend:
    """Resolves HFP/HSP BlueZ sources via PipeWire and opens isolated capture streams."""

    def __init__(
        self,
        adapter_path: Callable[[str], str | None],
        gateway_check: Callable[[str], bool] | None = None,
    ) -> None:
        self._adapter_path = adapter_path
        self._gateway_check = gateway_check or (lambda _a: True)

    async def has_source(self, adapter_id: str, address: str) -> dict:
        if not self._gateway_check(adapter_id):
            return {
                "available": False,
                "profile": None,
                "reason": "gateway_unavailable",
            }
        root = self._adapter_path(adapter_id)
        if not root:
            return {
                "available": False,
                "profile": None,
                "reason": "adapter_unavailable",
            }
        try:
            graph = await snapshot()
        except Exception:
            return {
                "available": False,
                "profile": None,
                "reason": "source_unavailable",
            }
        src = graph.source(root, address)
        if src is None:
            return {
                "available": False,
                "profile": None,
                "reason": "source_unavailable",
            }
        return {"available": True, "profile": src.profile, "reason": None}

    async def open_capture(
        self,
        adapter_id: str,
        address: str,
        *,
        valid: Callable[[], bool],
        on_error: Callable[[str], None],
    ) -> PipeWireCaptureStream:
        if not valid():
            raise Fault("disconnected", 409)
        if not self._gateway_check(adapter_id):
            raise Fault("source_unavailable", 409)
        root = self._adapter_path(adapter_id)
        if not root:
            raise Fault("adapter_unavailable", 409)
        graph = await snapshot()
        src = graph.source(root, address)
        if src is None:
            raise Fault(
                "source_unavailable",
                409,
                recovery="Ensure the headset HFP/HSP source profile is connected and retry.",
            )
        token = str(uuid4())
        target = str(src.serial) if src.serial is not None else src.name
        process = await asyncio.create_subprocess_exec(
            "pw-cat",
            "--record",
            "--raw",
            "--rate",
            str(PCM_SAMPLE_RATE),
            "--channels",
            str(PCM_CHANNELS),
            "--format",
            "s16",
            "--target",
            target,
            "-",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=protected_capture_env(token),
        )
        return PipeWireCaptureStream(
            process, Graph(), src, token, valid=valid, on_error=on_error
        )
