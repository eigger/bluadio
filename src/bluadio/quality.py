"""Per-output preferences. Only select advertised profiles of the approved card."""

import asyncio
import re

from .graph import DEVICE, LINK, NODE, Graph, Sink, snapshot
from .host import environment

CODECS = ("quality", "ldac", "aptx_hd", "aptx", "aac", "sbc_xq", "sbc")
RATES = ("44100", "48000", "88200", "96000", "192000")


def details(graph: Graph, sink: Sink) -> dict:
    info = graph.objects.get(sink.id, {}).get("info", {})
    props = info.get("props") or {}
    result = {}
    codec = props.get("api.bluez5.codec")
    if isinstance(codec, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,40}", codec):
        result["codec"] = codec
    formats = (info.get("params") or {}).get("Format") or []
    if len(formats) == 1 and isinstance(formats[0], dict):
        fmt = formats[0]
        for key in ("rate", "channels"):
            if type(fmt.get(key)) is int and fmt[key] > 0:
                result[key] = fmt[key]
        if isinstance(fmt.get("format"), str):
            result["format"] = fmt["format"]
    return result


def advertised_profile(
    graph: Graph, sink: Sink, preference: str
) -> tuple[str, int] | None:
    if not isinstance(sink.device, int) or preference not in CODECS:
        return None
    devices = dict(graph.props(DEVICE))
    name = devices.get(sink.device, {}).get("device.name")
    if not isinstance(name, str) or not re.fullmatch(
        r"bluez_card\.[A-Za-z0-9_.-]+", name
    ):
        return None
    if sum(p.get("device.name") == name for p in devices.values()) != 1:
        return None
    params = graph.objects[sink.device]["info"].get("params") or {}
    profiles = [
        p
        for p in params.get("EnumProfile") or []
        if isinstance(p, dict)
        and p.get("available") != "no"
        and type(p.get("index")) is int
    ]
    active = params.get("Profile") or []
    if len(active) != 1 or not isinstance(active[0], dict):
        return None
    choices = (
        ("a2dp-auto-prefer-quality", "a2dp-sink")
        if preference == "quality"
        else ("a2dp-sink-" + preference,)
    )
    for choice in choices:
        for p in profiles:
            match = p.get("name") == choice
            if preference != "quality" and p.get("name") == "a2dp-sink":
                match = bool(
                    re.search(
                        r"\bcodec " + preference.replace("_", "[-_ ]") + r"\)",
                        str(p.get("description", "")),
                        re.I,
                    )
                )
            if match:
                return name, p["index"]
    return None


def profile(graph: Graph, sink: Sink, preference: str) -> tuple[str, int] | None:
    target = advertised_profile(graph, sink, preference)
    if target and isinstance(sink.device, int):
        active = graph.objects[sink.device]["info"]["params"]["Profile"][0]
        if active.get("index") != target[1]:
            return target
    return None


# MPV carries 24-bit samples in s32. Only the ALSA node can select their packing.
PCM24 = ("S24LE", "S24_32LE")
FORMATS = {
    "S16LE": "s16",
    "S32LE": "s32",
    "F32LE": "float",
    **dict.fromkeys(PCM24, "s32"),
}
WIRED = (*RATES, *(f"{rate}/{fmt}" for rate in RATES for fmt in FORMATS))


def includes(value: object, candidate: int | str) -> bool:
    """pw-dump represents SPA choices by default/altN or min/max/step."""
    if not isinstance(value, dict):
        return value == candidate
    if "min" in value or "max" in value:
        low, high, step = value.get("min"), value.get("max"), value.get("step", 1)
        return (
            isinstance(candidate, int)
            and type(low) is int
            and type(high) is int
            and type(step) is int
            and step > 0
            and low <= candidate <= high
            and (candidate - low) % step == 0
        )
    return any(
        v == candidate
        for k, v in value.items()
        if k == "default" or re.fullmatch(r"alt[0-9]+", k)
    )


def node_format(graph: Graph, sink: Sink) -> str | None:
    """Read the ALSA preference separately from the currently negotiated Format."""
    if (
        not re.fullmatch(r"alsa_output\.[A-Za-z0-9_.:-]+", sink.name)
        or sink.serial is None
    ):
        return None
    params = graph.objects[sink.id]["info"].get("params") or {}
    for props in params.get("Props") or []:
        values = props.get("params") if isinstance(props, dict) else None
        if isinstance(values, list):
            for key, value in zip(values[::2], values[1::2]):
                if key == "audio.format" and isinstance(value, str):
                    return value
    return None


def idle(graph: Graph, sink: Sink) -> bool:
    return graph.objects[sink.id]["info"].get("state") == "suspended" and not any(
        item.get("type") == LINK and item["info"].get("input-node-id") == sink.id
        for item in graph.objects.values()
    )


def silent(graph: Graph, adapter: str, address: str) -> bool | None:
    """Whether no node of this speaker runs. Calls do not show up as A2DP in BlueZ.

    None if this PipeWire does not know the speaker.
    """
    path = f"{adapter}/dev_{address.upper().replace(':', '_')}"
    cards = {i for i, p in graph.props(DEVICE) if p.get("api.bluez5.path") == path}
    if not cards:
        return None
    return not any(
        p.get("device.id") in cards
        and graph.objects[i]["info"].get("state") == "running"
        for i, p in graph.props(NODE)
    )


def supported(graph: Graph, sink: Sink, wired: bool) -> list[str]:
    if not wired:
        return [code for code in CODECS if advertised_profile(graph, sink, code)]
    params = graph.objects[sink.id]["info"].get("params") or {}
    options = set()
    for fmt in params.get("EnumFormat") or []:
        if (
            not isinstance(fmt, dict)
            or fmt.get("mediaType") != "audio"
            or fmt.get("mediaSubtype") != "raw"
        ):
            continue
        for rate in RATES:
            if includes(fmt.get("rate"), int(rate)):
                options.add(rate)
                for sample in FORMATS:
                    if sample in PCM24 and node_format(graph, sink) not in (
                        "UNKNOWN",
                        sample,
                    ):
                        continue
                    if includes(fmt.get("format"), sample):
                        options.add(f"{rate}/{sample}")
    return [key for key in WIRED if key in options]


async def select_profile(name: str, index: int) -> bool:
    return await set_param(name, "Profile", f"{{ index: {index}, save: false }}")


async def set_format(sink: Sink, fmt: str) -> bool:
    return await set_param(
        sink.name, "Props", f'{{ params: [ "audio.format", "{fmt}" ] }}'
    )


async def restore_format(adapter: str, sink: Sink, fmt: str) -> None:
    """Never overwrite a replacement node or a concurrent format edit."""
    graph = await snapshot()
    if graph.sink(adapter, adapter) == sink and node_format(graph, sink) == fmt:
        if not await set_format(sink, "UNKNOWN"):
            raise OSError("format restore failed")
        check = await snapshot()
        if (
            check.sink(adapter, adapter) == sink
            and node_format(check, sink) != "UNKNOWN"
        ):
            raise OSError("format restore unconfirmed")


async def set_param(name: str, param: str, body: str) -> bool:
    try:
        proc = await asyncio.create_subprocess_exec(
            "pw-cli",
            "set-param",
            name,
            param,
            body,
            env=environment(),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return False
    try:
        async with asyncio.timeout(2):
            return await proc.wait() == 0
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
