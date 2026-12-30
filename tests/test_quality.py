"""Output preferences never substitute for observed parameters."""

import asyncio

import pytest

from bluadio.graph import DEVICE, NODE, Graph
from bluadio.player import Playback, arguments
from bluadio.quality import details, profile, silent, supported


def card():
    graph = Graph()
    graph.objects = {
        2: {
            "type": DEVICE,
            "info": {
                "props": {
                    "device.name": "bluez_card.AA_BB",
                    "api.bluez5.path": "adapter/dev_test",
                },
                "params": {
                    "Profile": [{"index": 1}],
                    "EnumProfile": [
                        {"index": 1, "name": "a2dp-sink-sbc"},
                        {
                            "index": 2,
                            "name": "a2dp-sink",
                            "description": "High Fidelity Playback (A2DP Sink, codec LDAC)",
                        },
                        {"index": 3, "name": "a2dp-sink-aac", "available": "no"},
                    ],
                },
            },
        },
        4: {
            "type": NODE,
            "info": {
                "props": {
                    "device.id": 2,
                    "node.name": "test",
                    "media.class": "Audio/Sink",
                    "api.bluez5.address": "test",
                    "api.bluez5.profile": "a2dp-sink",
                    "api.bluez5.codec": "sbc",
                    "object.serial": 6,
                },
                "params": {
                    "Format": [{"rate": 48000, "channels": 2, "format": "S16LE"}]
                },
            },
        },
    }
    return graph


def test_observed_and_supported():
    graph = card()
    sink = graph.sink("adapter", "test")
    assert details(graph, sink) == {
        "codec": "sbc",
        "rate": 48000,
        "channels": 2,
        "format": "S16LE",
    }
    for wanted in ("quality", "ldac"):
        assert profile(graph, sink, wanted) == ("bluez_card.AA_BB", 2)
    for wanted in ("sbc", "aac", "aptx"):
        assert profile(graph, sink, wanted) is None
    for label, code in (("aptX HD", "aptx_hd"), ("SBC-XQ", "sbc_xq")):
        graph.objects[2]["info"]["params"]["EnumProfile"][1]["description"] = (
            f"High Fidelity Playback (A2DP Sink, codec {label})"
        )
        assert profile(graph, sink, code) == ("bluez_card.AA_BB", 2)
    graph.objects[7] = graph.objects[2]
    assert profile(graph, sink, "ldac") is None
    graph.objects[4]["info"] = {}
    assert details(graph, sink) == {}


def test_silent_covers_every_node_of_one_speaker():
    graph = card()
    graph.objects[2]["info"]["props"]["api.bluez5.path"] = "/hci0/dev_AA_BB"
    # The microphone of a call. BlueZ reports no A2DP stream for it.
    call = {"props": {"device.id": 2, "media.class": "Audio/Source"}}
    graph.objects[5] = {"type": NODE, "info": call}
    for state in ("suspended", "idle"):
        call["state"] = state
        assert silent(graph, "/hci0", "aa:bb")
    call["state"] = "running"
    assert not silent(graph, "/hci0", "aa:bb")
    assert silent(graph, "/hci0", "AA:BC") is silent(graph, "/hci1", "AA:BB") is None
    assert silent(Graph(), "/hci0", "AA:BB") is None


@pytest.mark.asyncio
async def test_switch_before_spawn(monkeypatch):
    track = Playback(
        "adapter",
        "test",
        {"volume": 0.2, "muted": False, "output_preference": "ldac"},
        lambda: [],
        lambda: True,
        lambda _: None,
    )
    track.graph = card()
    track.inspect()

    async def switch(name, index):
        assert (name, index) == ("bluez_card.AA_BB", 2)
        node = track.graph.objects.pop(4)
        track.inspect()
        node["info"]["props"]["api.bluez5.codec"] = "ldac"
        track.graph.objects[9] = node
        track.graph.objects[2]["info"]["params"]["Profile"] = [{"index": 2}]
        track.inspect()
        return True

    monkeypatch.setattr("bluadio.player.select_profile", switch)
    await track.configure_output(asyncio.current_task())
    assert track.sink.id == 9
    assert track.progress()["output_audio"]["codec"] == "ldac"
    await track.close()


def test_rate_override_only_when_explicit():
    assert "--audio-samplerate=96000" in arguments(1, "dac", 0.3, False, "96000")
    for value in ("auto", "ldac", "123"):
        assert not any(
            option.startswith("--audio-samplerate")
            for option in arguments(1, "dac", 0.3, False, value)
        )


def test_supported_profiles_and_pcm_pairs():
    graph = card()
    sink = graph.sink("adapter", "test")
    assert supported(graph, sink, False) == ["quality", "ldac", "sbc"]
    params = graph.objects[sink.id]["info"]["params"]
    assert supported(graph, sink, True) == []
    raw = {"mediaType": "audio", "mediaSubtype": "raw"}
    params["EnumFormat"] = [
        {**raw, "rate": {"default": 48000, "alt1": 44100}, "format": "S16LE"},
        {
            **raw,
            "rate": {"min": 96000, "max": 192000, "step": 96000},
            "format": {"default": "S32LE", "alt1": "F32LE"},
        },
        {**raw, "rate": 88200, "mediaSubtype": "iec958", "format": "S16LE"},
    ]
    assert set(supported(graph, sink, True)) == {
        "44100",
        "44100/S16LE",
        "48000",
        "48000/S16LE",
        "96000",
        "96000/S32LE",
        "96000/F32LE",
        "192000",
        "192000/S32LE",
        "192000/F32LE",
    }
    opts = arguments(1, "dac", 0.3, False, "96000/S32LE")
    assert "--audio-format=s32" in opts and "--audio-samplerate=96000" in opts


def wired_card(fmt):
    graph = card()
    graph.objects[2]["info"]["props"] = {
        "device.api": "alsa",
        "device.name": "usb-test",
        "device.bus": "usb",
    }
    info = graph.objects[4]["info"]
    info["state"] = "suspended"
    info["props"] = {
        "node.name": "alsa_output.test",
        "device.id": 2,
        "media.class": "Audio/Sink",
        "object.serial": 88,
    }
    info["params"] = {
        "Props": [{}, {"params": ["audio.format", "UNKNOWN"]}],
        "EnumFormat": [
            {"mediaType": "audio", "mediaSubtype": "raw", "format": fmt, "rate": 48000}
        ],
    }
    (adapter,) = graph.outputs()
    return graph, adapter, graph.sink(adapter, adapter)


@pytest.mark.parametrize("fmt", ["S24LE", "S24_32LE"])
async def test_24bit_restore_guards(monkeypatch, fmt):
    from unittest.mock import AsyncMock

    from bluadio.quality import restore_format

    graph, adapter, sink = wired_card(fmt)
    info = graph.objects[4]["info"]
    assert supported(graph, sink, True) == ["48000", "48000/" + fmt]
    assert "--audio-format=s32" in arguments(1, sink.name, 0.1, False, "48000/" + fmt)
    monkeypatch.setattr("bluadio.quality.snapshot", AsyncMock(return_value=graph))
    change = AsyncMock(return_value=True)
    monkeypatch.setattr("bluadio.quality.set_format", change)
    values = info["params"]["Props"][1]["params"]
    values[1] = "S16LE"
    assert supported(graph, sink, True) == ["48000"]
    await restore_format(adapter, sink, fmt)
    values[1] = fmt
    info["props"]["object.serial"] = 99
    await restore_format(adapter, sink, fmt)
    change.assert_not_awaited()
    info["props"]["object.serial"] = 88
    with pytest.raises(OSError, match="unconfirmed"):
        await restore_format(adapter, sink, fmt)
    change.assert_awaited_once_with(sink, "UNKNOWN")


@pytest.mark.parametrize("busy", [True, False])
async def test_stop_during_format_setup(monkeypatch, busy):
    graph, adapter, sink = wired_card("S24LE")
    if busy:
        graph.objects[4]["info"]["state"] = "running"
    order = []
    configured = asyncio.Event()

    async def change(*args):
        order.append("change")
        return True

    async def restore(*args):
        order.append("restore")

    async def kill(self):
        order.append("kill")

    async def play(self):
        self.graph, self.sink = graph, sink
        await self.configure_output(asyncio.current_task())
        configured.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("bluadio.player.set_format", change)
    monkeypatch.setattr("bluadio.player.restore_format", restore)
    monkeypatch.setattr(Playback, "kill", kill)
    monkeypatch.setattr(Playback, "play", play)
    track = Playback(
        adapter,
        adapter,
        {"volume": 0.1, "muted": False, "output_preference": "48000/S24LE"},
        lambda: [],
        lambda: True,
        lambda _: None,
    )
    await asyncio.wait_for(configured.wait(), 1)
    await track.close()
    if busy:
        assert track.fallback == "output_busy" and set(order) == {"kill"}
    else:
        assert order[:3] == ["change", "kill", "restore"]
        assert order.count("restore") == 1
