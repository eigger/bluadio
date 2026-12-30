"""Observe the PipeWire graph. Never changes links, defaults or global settings."""

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass

from .host import environment
from .ledger import Fault

NODE = "PipeWire:Interface:Node"
LINK = "PipeWire:Interface:Link"
DEVICE = "PipeWire:Interface:Device"


@dataclass(frozen=True)
class Sink:
    id: int
    name: str
    serial: object
    device: object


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

    def sink(self, adapter: str, address: str) -> Sink | None:
        """An A2DP output of this speaker through this controller, or nothing."""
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
