"""Exercise the internal finite-source path with isolated virtual outputs.

Run in a Linux environment with MPV, PipeWire and WirePlumber installed. This
uses private virtual sinks and does not connect to Bluetooth hardware.
"""

import asyncio
from pathlib import Path

import audio_smoke as mod


async def scenario(lab):
    from bluadio.player import Player

    player = Player(lambda _: mod.ADAPTER, lambda: [])
    payload = mod.tone(15)

    async def feed(write):
        await write(payload)

    mark = len(lab.seen)
    await player.command(
        "A",
        "adapter",
        mod.SPEAKERS["A"],
        "play_url",
        {
            "url": "unused",
            "feed": feed,
            "volume": 0.3,
            "muted": False,
            "retain_finite_source": True,
        },
        lambda: True,
        lambda e: lab.ends.append(("A", e)),
    )
    try:
        for cycle in range(2):
            await asyncio.sleep(1)
            p = player.active["A"]
            await lab.until(lambda: player.finite_ready("A"), seconds=10)
            await player.command("A", "", "", "pause", {}, lambda: True, None)
            pos = await player.suspend_finite("A", lambda: True)
            print("saved", cycle + 1, pos, flush=True)
            lab.nodes["A"].kill()
            await lab.nodes["A"].wait()
            await lab.until(lambda: lab.id("bluez_output.A.1") is None)
            await lab.sink("A", 0, **{"priority.session": 2000})
            await asyncio.sleep(0.5)
            out = await player.restore_finite(
                "A",
                "adapter",
                mod.SPEAKERS["A"],
                lambda: True,
                lambda e: lab.ends.append(("A", e)),
            )
            p = player.active["A"]
            print(
                "restored",
                cycle + 1,
                p.progress()["position"],
                lab.targets(mark),
                flush=True,
            )
            assert (
                out["playback"] == "paused"
                and abs(p.progress()["position"] - pos) < 0.1
            )
            await player.command("A", "", "", "resume", {}, lambda: True, None)
            assert lab.targets(mark) == {"bluez_output.A.1"}
    finally:
        await player.stop("A")


if __name__ == "__main__":
    mod.scenarios = scenario
    asyncio.run(asyncio.wait_for(mod.main(Path("/")), 60))
