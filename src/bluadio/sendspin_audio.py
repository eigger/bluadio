"""Isolated PipeWire PCM output stream for Sendspin playback.

Always targets a single verified BlueZ A2DP or ALSA sink with zero-fallback
PIPEWIRE_PROPS and live graph verification. Applies software volume/mute
scaling on the individual stream without modifying group or system volume.
"""

import array
import asyncio
import sys
from collections.abc import Callable
from contextlib import suppress
from uuid import uuid4

from .graph import Graph, Sink, snapshot
from .host import environment
from .ledger import Fault

EXIT_TIMEOUT_S = 3.0
LINK_TIMEOUT_S = 5.0

_PW_FORMATS = {
    16: "s16",
    24: "s24",
    32: "s32",
}


def protected_sendspin_env(token: str) -> dict[str, str]:
    """Pin pw-cat playback strictly to the target sink with no fallback."""
    env = environment()
    for name in ("PIPEWIRE_NODE", "PIPEWIRE_AUTOCONNECT", "PIPEWIRE_ALSA"):
        env.pop(name, None)
    env["PIPEWIRE_PROPS"] = (
        "{ node.dont-fallback=true node.linger=true "
        "node.dont-reconnect=true node.dont-move=true "
        "node.follow-default-target=false state.restore-props=false "
        f'state.restore-target=false bluadio.playback="{token}" }}'
    )
    return env


def scale_pcm(data: bytes, bit_depth: int, volume: float, muted: bool) -> bytes:
    """Apply individual stream gain/mute to interleaved little-endian PCM."""
    if not data:
        return data
    if muted or volume <= 0.0:
        return bytes(len(data))
    if volume >= 1.0:
        return data
    gain = max(0.0, min(1.0, volume))
    if bit_depth == 16:
        count = len(data) // 2
        if count == 0:
            return b""
        samples = array.array("h")
        samples.frombytes(data[: count * 2])
        if sys.byteorder != "little":
            samples.byteswap()
        scaled = array.array(
            "h",
            (max(-32768, min(32767, int(sample * gain))) for sample in samples),
        )
        if sys.byteorder != "little":
            scaled.byteswap()
        return scaled.tobytes()
    if bit_depth == 24:
        out = bytearray(len(data))
        for i in range(0, len(data) - 2, 3):
            val = int.from_bytes(data[i : i + 3], "little", signed=True)
            val = max(-8388608, min(8388607, int(val * gain)))
            out[i : i + 3] = val.to_bytes(3, "little", signed=True)
        return bytes(out)
    if bit_depth == 32:
        count = len(data) // 4
        if count == 0:
            return b""
        samples = array.array("i")
        samples.frombytes(data[: count * 4])
        if sys.byteorder != "little":
            samples.byteswap()
        scaled = array.array(
            "i",
            (
                max(-2147483648, min(2147483647, int(sample * gain)))
                for sample in samples
            ),
        )
        if sys.byteorder != "little":
            scaled.byteswap()
        return scaled.tobytes()
    return data


class PipeWireSendspinOutput:
    """Single-use pw-cat playback stream guarded by PipeWire graph verification."""

    def __init__(self, adapter_path: Callable[[str], str | None] | None = None) -> None:
        self._adapter_path = adapter_path or (lambda a: a)
        self._process: asyncio.subprocess.Process | None = None
        self._graph: Graph | None = None
        self._sink: Sink | None = None
        self._token = ""
        self._valid: Callable[[], bool] = lambda: False
        self._on_error: Callable[[str], None] = lambda _code: None
        self._monitor_task: asyncio.Task | None = None
        self._verified = asyncio.Event()
        self._closed = True
        self._error: str | None = None
        self._volume = 0.5
        self._duck_factor = 1.0
        self._muted = False
        self._bit_depth = 16
        self._finishing = False
        self._delay_ms = 50.0
        self._clear_epoch = 0
        self._io_lock = asyncio.Lock()
        self._adapter_id = ""
        self._address = ""
        self._audio_format: dict = {}

    def _on_graph_change(self) -> None:
        if self._closed or self._graph is None or self._sink is None:
            return
        if not self._valid():
            self._fail("disconnected")
            return
        if not self._graph.present(self._sink):
            self._fail("sink_missing")
            return
        try:
            linked = self._graph.linked(self._token, self._sink)
        except Fault:
            self._fail("sink_missing")
            return
        if linked:
            self._verified.set()
        elif self._verified.is_set() and not self._finishing:
            self._fail("sink_missing")

    def _fail(self, code: str) -> None:
        if self._closed or self._error is not None:
            return
        self._error = code
        self._verified.set()
        if self._process is not None and self._process.returncode is None:
            with suppress(ProcessLookupError):
                self._process.kill()
        self._on_error(code)

    async def _monitor(self) -> None:
        assert self._graph is not None
        try:
            await self._graph.monitor(self._on_graph_change)
        except asyncio.CancelledError:
            raise
        except Exception:
            if not self._closed:
                self._fail("sink_missing")

    async def _spawn_and_verify(
        self, sink: Sink, rate: int, channels: int, pw_format: str
    ) -> None:
        self._finishing = False
        self._token = str(uuid4())
        self._graph = Graph()
        self._sink = sink
        self._error = None
        self._closed = False
        self._verified = asyncio.Event()
        target = str(sink.serial) if sink.serial is not None else sink.name
        self._process = await asyncio.create_subprocess_exec(
            "pw-cat",
            "--playback",
            "--raw",
            "--rate",
            str(rate),
            "--channels",
            str(channels),
            "--format",
            pw_format,
            "--target",
            target,
            "-",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            env=protected_sendspin_env(self._token),
        )
        self._monitor_task = asyncio.create_task(self._monitor())
        ver_task = asyncio.create_task(self._verified.wait())
        exit_task = asyncio.create_task(self._process.wait())
        try:
            done, pending = await asyncio.wait(
                (ver_task, exit_task),
                timeout=LINK_TIMEOUT_S,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            if not done or (exit_task in done and not self._verified.is_set()):
                await self._stop_process()
                raise Fault("sink_missing", 409)
            if self._error is not None:
                code = self._error
                await self._stop_process()
                raise Fault(code, 409)
        finally:
            for task in (ver_task, exit_task):
                if not task.done():
                    task.cancel()

    async def _stop_process(self) -> bool:
        proc = self._process
        if proc is None:
            self._graph = None
            return True
        self._verified.set()
        monitor = self._monitor_task
        self._monitor_task = None
        if monitor is not None and not monitor.done():
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
        if proc.stdin is not None and not proc.stdin.is_closing():
            with suppress(OSError):
                proc.stdin.close()
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
            try:
                await asyncio.wait_for(proc.wait(), timeout=EXIT_TIMEOUT_S)
            except (TimeoutError, ProcessLookupError):
                pass
        if proc.returncode is None:
            # Keep self._process so retries never falsely confirm termination.
            return False
        self._process = None
        self._graph = None
        return True

    async def start(
        self,
        adapter_id: str,
        address: str,
        audio_format: dict,
        *,
        valid: Callable[[], bool],
        on_error: Callable[[str], None],
    ) -> None:
        async with self._io_lock:
            self._closed = True
            if not await self._stop_process():
                raise Fault("sink_missing", 409)
            self._sink = None
            if not valid():
                raise Fault("disconnected", 409)
            rate = int(audio_format.get("sample_rate", 48000))
            channels = int(audio_format.get("channels", 2))
            bit_depth = int(audio_format.get("bit_depth", 16))
            pw_format = _PW_FORMATS.get(bit_depth)
            if (
                pw_format is None
                or rate not in (44100, 48000)
                or channels not in (1, 2)
            ):
                raise Fault("unsupported_media", 422)
            root = (
                adapter_id
                if adapter_id.startswith("pw-")
                else self._adapter_path(adapter_id)
            )
            if not root:
                raise Fault("adapter_unavailable", 409)
            graph = await snapshot()
            sink = graph.sink(root, address)
            if sink is None:
                raise Fault("sink_missing", 409)
            self._valid = valid
            self._on_error = on_error
            self._bit_depth = bit_depth
            self._duck_factor = 1.0
            self._adapter_id = adapter_id
            self._address = address
            self._audio_format = dict(audio_format)
            self._delay_ms = self._estimate_delay_ms(graph, sink, adapter_id, rate)
            await self._spawn_and_verify(sink, rate, channels, pw_format)

    @staticmethod
    def _estimate_delay_ms(
        graph: Graph, sink: Sink, adapter_id: str, rate: int
    ) -> float:
        if not adapter_id.startswith("pw-"):
            return 50.0
        objects = getattr(graph, "objects", None)
        entry = objects.get(sink.id) if isinstance(objects, dict) else None
        info = entry.get("info") if isinstance(entry, dict) else None
        props = (info.get("props") if isinstance(info, dict) else None) or {}
        latency = props.get("node.latency")
        if isinstance(latency, str) and "/" in latency:
            num_s, _, den_s = latency.partition("/")
            try:
                num, den = int(num_s), int(den_s)
                if num > 0 and den > 0:
                    return max(10.0, min(200.0, round(num / den * 1000.0, 1)))
            except ValueError:
                pass
        quantum = props.get("clock.quantum")
        if (
            isinstance(quantum, int)
            and not isinstance(quantum, bool)
            and quantum > 0
            and rate > 0
        ):
            return max(10.0, min(200.0, round(quantum / rate * 1000.0, 1)))
        return 25.0

    async def write_pcm(self, data: bytes) -> None:
        epoch = self._clear_epoch
        async with self._io_lock:
            if (
                self._clear_epoch != epoch
                or self._closed
                or self._error is not None
                or self._process is None
                or self._process.stdin is None
                or not self._verified.is_set()
            ):
                return
            if not self._valid():
                self._fail("disconnected")
                return
            scaled = scale_pcm(
                data, self._bit_depth, self._volume * self._duck_factor, self._muted
            )
            if (
                self._clear_epoch != epoch
                or self._closed
                or self._error is not None
                or self._process is None
                or self._process.stdin is None
            ):
                return
            try:
                self._process.stdin.write(scaled)
                await self._process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                self._fail("sink_missing")

    def set_volume(self, volume: float) -> float:
        self._volume = max(0.0, min(1.0, float(volume)))
        return self._volume

    def set_duck(self, factor: float) -> float:
        self._duck_factor = max(0.0, min(1.0, float(factor)))
        return self._duck_factor

    def set_mute(self, muted: bool) -> bool:
        self._muted = bool(muted)
        return self._muted

    async def finish(self) -> None:
        """Signal EOF and wait for pw-cat to drain before releasing the lease."""
        async with self._io_lock:
            proc = self._process
            if proc is None or proc.stdin is None or not self._valid() or self._error:
                raise Fault("playback_failed", 409)
            self._finishing = True
            proc.stdin.close()
            if await proc.wait() != 0:
                raise Fault("playback_failed", 409)

    async def clear(self) -> None:
        # Advance the clear epoch before locking so any queued write_pcm aborts.
        self._clear_epoch += 1
        async with self._io_lock:
            if (
                self._closed
                or self._error is not None
                or self._process is None
                or self._sink is None
            ):
                return
            if not self._valid():
                self._fail("disconnected")
                return
            sink = self._sink
            rate = int(self._audio_format.get("sample_rate", 48000))
            channels = int(self._audio_format.get("channels", 2))
            bit_depth = int(self._audio_format.get("bit_depth", 16))
            pw_format = _PW_FORMATS.get(bit_depth, "s16")
            confirmed = await self._stop_process()
            if not confirmed:
                # Never start a duplicate pw-cat while the old process is still alive.
                self._fail("sink_missing")
                return
            try:
                await self._spawn_and_verify(sink, rate, channels, pw_format)
            except Fault as exc:
                self._fail(exc.code)
            except Exception:
                self._fail("sink_missing")

    async def stop(self) -> bool:
        self._clear_epoch += 1
        self._closed = True
        self._duck_factor = 1.0
        async with self._io_lock:
            confirmed = await self._stop_process()
            if confirmed:
                self._sink = None
            return confirmed

    def is_running(self) -> bool:
        return (
            not self._closed
            and self._error is None
            and self._process is not None
            and self._process.returncode is None
        )

    def output_delay_ms(self) -> float:
        return self._delay_ms
