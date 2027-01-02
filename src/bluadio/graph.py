"""Observe the PipeWire graph. Never changes links, defaults or global settings."""

import asyncio
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass

from .device_info import wired_device_info
from .host import environment
from .ledger import Fault

NODE = "PipeWire:Interface:Node"
LINK = "PipeWire:Interface:Link"
DEVICE = "PipeWire:Interface:Device"
HFP_PROFILES = frozenset(
    {
        "headset-head-unit",
        "headset-head-unit-cvsd",
        "headset-head-unit-msbc",
        "headset-head-unit-lc3-swb",
    }
)


@dataclass(frozen=True)
class Sink:
    id: int
    name: str
    serial: object
    device: object


@dataclass(frozen=True)
class Source:
    id: int
    name: str
    serial: object
    device: object
    profile: str
    adapter: str = ""
    address: str = ""
    path: str = ""


class Graph:
    def __init__(self) -> None:
        self.objects: dict[int, dict] = {}

    def apply(self, changes: list[dict]) -> None:
        for item in changes:
            if item.get("info") is None:
                # Metadata has no info but is irrelevant here.
                self.objects.pop(item["id"], None)
            else:
                self.objects[item["id"]] = item

    def props(self, kind: str) -> list[tuple[int, dict]]:
        return [
            (i, o["info"].get("props") or {})
            for i, o in self.objects.items()
            if o.get("type") == kind
        ]

    def _iter_outputs(self) -> list[tuple[str, str, str, Sink, dict, dict]]:
        """Yield hardware ALSA sinks with shared filtering and stable key hashing."""
        devices = dict(self.props(DEVICE))
        nodes = self.props(NODE)
        result: list[tuple[str, str, str, Sink, dict, dict]] = []
        for i, p in nodes:
            name = p.get("node.name")
            d = devices.get(p.get("device.id", -1), {})
            if (
                p.get("media.class") != "Audio/Sink"
                or not name
                or d.get("device.api") != "alsa"
                or not d.get("device.name")
                or p.get("object.serial") is None
                or sum(q.get("node.name") == name for _, q in nodes) != 1
            ):
                continue
            profile = " ".join(
                str(v)
                for v in (
                    name,
                    p.get("device.profile.name"),
                    p.get("api.alsa.path"),
                    p.get("api.alsa.card.name"),
                    d.get("device.name"),
                )
            ).lower()
            if "hdmi" in profile:
                kind = "HDMI"
            elif d.get("device.bus") == "usb" or "usb-" in profile:
                kind = "USB DAC"
            elif any(x in profile for x in ("analog", "headphone", "bcm2835_audio")):
                kind = "AUX"
            else:
                continue
            identity = [
                d["device.name"],
                d.get("device.serial"),
                d.get("device.bus-path"),
                name,
            ]
            key = "pw-" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()
            label = p.get("node.description") or d.get("device.description") or kind
            result.append(
                (
                    key,
                    kind,
                    str(label)[:100],
                    Sink(i, name, p["object.serial"], p["device.id"]),
                    p,
                    d,
                )
            )
        return result

    def outputs(self) -> dict[str, tuple[str, str, Sink]]:
        """Only hardware ALSA sinks. Never use transient card or object numbers as IDs."""
        return {
            key: (kind, label, sink)
            for key, kind, label, sink, _, _ in self._iter_outputs()
        }

    def output_metadata(self) -> dict[str, dict[str, str]]:
        """Return PipeWire hardware metadata keyed by stable wired output ID."""
        result: dict[str, dict[str, str]] = {}
        for key, kind, _label, _sink, p, d in self._iter_outputs():
            if meta := wired_device_info(kind, p, d):
                result[key] = meta
        return result

    def sink(self, adapter: str, address: str) -> Sink | None:
        """Resolve exactly one approved hardware or A2DP output."""
        if adapter.startswith("pw-"):
            output = self.outputs().get(adapter)
            return output[2] if output and address == adapter else None
        devices = dict(self.props(DEVICE))
        found = []
        for i, p in self.props(NODE):
            path = devices.get(p.get("device.id", -1), {}).get("api.bluez5.path", "")
            if (
                p.get("media.class") == "Audio/Sink"
                and p.get("api.bluez5.profile") == "a2dp-sink"
                and str(p.get("api.bluez5.address", "")).upper() == address.upper()
                and path.startswith(adapter + "/")
                and p.get("node.name")
            ):
                found.append(
                    Sink(i, p["node.name"], p.get("object.serial"), p["device.id"])
                )
        return found[0] if len(found) == 1 else None

    def present(self, sink: Sink) -> bool:
        p = self.objects.get(sink.id, {}).get("info", {}).get("props", {})
        return p.get("node.name") == sink.name and p.get("object.serial") == sink.serial

    def source(self, adapter: str, address: str) -> Source | None:
        """Resolve exactly one approved HFP/HSP Bluetooth source (never monitor/default)."""
        if not adapter or adapter.startswith("pw-"):
            return None
        devices = dict(self.props(DEVICE))
        target = address.upper()
        found: list[Source] = []
        for i, p in self.props(NODE):
            name = p.get("node.name")
            prof = p.get("api.bluez5.profile")
            path = devices.get(p.get("device.id", -1), {}).get("api.bluez5.path", "")
            if (
                p.get("media.class") == "Audio/Source"
                and isinstance(prof, str)
                and prof in HFP_PROFILES
                and str(p.get("api.bluez5.address", "")).upper() == target
                and isinstance(path, str)
                and path.startswith(adapter + "/")
                and p.get("object.serial") is not None
                and isinstance(name, str)
                and bool(name)
                and not name.endswith(".monitor")
            ):
                found.append(
                    Source(
                        i,
                        name,
                        p.get("object.serial"),
                        p.get("device.id"),
                        prof,
                        adapter,
                        target,
                        path,
                    )
                )
        return found[0] if len(found) == 1 else None

    def source_present(self, source: Source) -> bool:
        return bool(source.adapter and source.address and source.path) and (
            self.source(source.adapter, source.address) == source
        )

    def incoming(self, node: int) -> set[int]:
        return {
            o["info"]["output-node-id"]
            for o in self.objects.values()
            if o.get("type") == LINK and o["info"]["input-node-id"] == node
        }

    def source_linked(self, token: str, source: Source) -> bool:
        """True when all capture input strictly originates from the approved HFP/HSP source.

        Never allows default microphones, monitors, or other Bluetooth devices.
        """
        nodes = dict(self.props(NODE))
        streams = [i for i, p in nodes.items() if p.get("bluadio.capture") == token]
        complete = bool(streams)
        for stream in streams:
            senders = self.incoming(stream)
            complete = complete and bool(senders)
            for sender in senders:
                if sender == source.id:
                    continue
                p = nodes.get(sender, {})
                group = p.get("node.link-group")
                if (
                    not group
                    or source.device is None
                    or p.get("device.id") != source.device
                    or str(p.get("bluez5.source-loopback")).lower() != "true"
                ):
                    raise Fault("source_missing", 409)
                inputs = [
                    i
                    for i, q in nodes.items()
                    if i != sender and q.get("node.link-group") == group
                ]
                upstream = set().union(*(self.incoming(i) for i in inputs))
                if upstream - {source.id}:
                    raise Fault("source_missing", 409)
                complete = complete and bool(upstream)
        return complete

    def peers(self, node: int) -> set[int]:
        return {
            o["info"]["input-node-id"]
            for o in self.objects.values()
            if o.get("type") == LINK and o["info"]["output-node-id"] == node
        }

    def linked(self, token: str, sink: Sink) -> bool:
        """True when all audio reaches the sink, False when none flows anywhere.

        WirePlumber may place its own per-device loopback before the A2DP node.
        Accept it only while its other end feeds the same speaker.
        """
        nodes = dict(self.props(NODE))
        streams = [i for i, p in nodes.items() if p.get("bluadio.playback") == token]
        complete = bool(streams)
        for stream in streams:
            peers = self.peers(stream)
            complete = complete and bool(peers)
            for peer in peers:
                if peer == sink.id:
                    continue
                p = nodes.get(peer, {})
                group = p.get("node.link-group")
                if (
                    not group
                    or p.get("device.id") != sink.device
                    or str(p.get("bluez5.sink-loopback")).lower() != "true"
                ):
                    raise Fault("sink_missing")
                outputs = [
                    i
                    for i, q in nodes.items()
                    if i != peer and q.get("node.link-group") == group
                ]
                reached = set().union(*(self.peers(i) for i in outputs))
                if reached - {sink.id}:
                    raise Fault("sink_missing")
                complete = complete and bool(reached)
        return complete

    async def monitor(self, changed: Callable[[], None]) -> None:
        process = await asyncio.create_subprocess_exec(
            "pw-dump",
            "--monitor",
            "--no-colors",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=environment(),
            limit=2**20,
        )
        try:
            assert process.stdout
            lines: list[bytes] = []
            while line := await process.stdout.readline():
                lines.append(line)
                if line.rstrip() == b"]":
                    self.apply(json.loads(b"".join(lines)))
                    lines.clear()
                    changed()
            raise Fault("sink_missing")
        finally:
            if process.returncode is None:
                process.kill()
            await process.wait()


async def snapshot() -> Graph:
    process = await asyncio.create_subprocess_exec(
        "pw-dump",
        "--no-colors",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=environment(),
    )
    try:
        async with asyncio.timeout(2):
            raw, _ = await process.communicate()
    finally:
        if process.returncode is None:
            process.kill()
            await process.communicate()
    if process.returncode:
        raise Fault("sink_missing")
    graph = Graph()
    graph.apply(json.loads(raw))
    return graph


def wired_outputs(graph: Graph) -> list[dict]:
    metadata = graph.output_metadata()
    result = []
    for key, (kind, name, _) in graph.outputs().items():
        item: dict = {
            "adapter_id": key,
            "name": name,
            "output_type": kind,
            "transport": "local",
            "available": True,
            "capacity": 1,
            "active_speaker_ids": [],
            "error_code": None,
        }
        if meta := metadata.get(key):
            item["device_info"] = meta
        result.append(item)
    return result
