"""Internal finite-source suspension never assumes an unavailable track."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bluadio.ledger import Fault
from bluadio.player import Player


def playback():
    return SimpleNamespace(
        ended=False,
        values={"pause": True, "volume": 40, "mute": False},
        finite_source_complete=True,
        finite_source=bytearray(b"finite audio"),
        seekable=[0, 8],
        args={"url": "https://example.invalid/private", "volume": 0.4, "muted": False},
        progress=lambda: {"position": 3.0},
        call=AsyncMock(side_effect=lambda _, name: True if name == "pause" else 3.0),
        close=AsyncMock(),
    )


@pytest.mark.asyncio
async def test_only_confirmed_paused_complete_track_can_be_suspended():
    player = Player(lambda _: "adapter", lambda: [])
    current = playback()
    player.active["sid"] = current
    current.values["pause"] = False
    with pytest.raises(Fault):
        await player.suspend_finite("sid", lambda: True)
    current.close.assert_not_awaited()
    current.values["pause"] = True
    current.finite_source_complete = False
    with pytest.raises(Fault):
        await player.suspend_finite("sid", lambda: True)
    current.close.assert_not_awaited()
    current.finite_source_complete = True
    assert await player.suspend_finite("sid", lambda: True) == 3.0
    assert player.suspended_finite["sid"][0] == b"finite audio"
    assert "sid" not in player.active
    await player.stop("sid")
    assert not player.suspended_finite


@pytest.mark.asyncio
async def test_changed_owner_after_decoder_close_discards_source():
    player = Player(lambda _: "adapter", lambda: [])
    current = playback()
    player.active["sid"] = current
    valid = [True]

    async def close():
        valid[0] = False

    current.close.side_effect = close
    with pytest.raises(Fault):
        await player.suspend_finite("sid", lambda: valid[0])
    assert not player.active and not player.suspended_finite


@pytest.mark.asyncio
async def test_feed_discards_source_when_limit_is_exceeded(monkeypatch):
    from unittest.mock import Mock

    from bluadio import player as module

    monkeypatch.setattr(module, "FINITE_SOURCE_LIMIT", 4)
    pipe = SimpleNamespace(write=Mock(), drain=AsyncMock(), close=Mock())
    current = module.Playback.__new__(module.Playback)
    current.process = SimpleNamespace(stdin=pipe)
    current.finite_source = bytearray()
    current.finite_source_complete = False

    async def feed(write):
        await write(b"123")
        await write(b"45")

    current.args = {"feed": feed}
    await current.feed()
    assert current.finite_source is None
    assert current.finite_source_complete is False
    assert pipe.write.call_count == 2


@pytest.mark.asyncio
async def test_inexact_pause_and_failed_output_are_not_retried():
    player = Player(lambda _: None, lambda: [])
    current = playback()
    player.active["sid"] = current
    current.call.side_effect = lambda _, name: False if name == "pause" else 3.0
    with pytest.raises(Fault):
        await player.suspend_finite("sid", lambda: True)
    current.close.assert_not_awaited()
    current.call.side_effect = lambda _, name: True if name == "pause" else 3.0
    await player.suspend_finite("sid", lambda: True)
    with pytest.raises(Fault):
        await player.restore_finite(
            "sid", "adapter", "address", lambda: True, lambda _: None
        )
    assert "sid" not in player.suspended_finite
    with pytest.raises(Fault):
        await player.restore_finite(
            "sid", "adapter", "address", lambda: True, lambda _: None
        )


def test_finite_preflight_requires_complete_current_seekable_source():
    player = Player(lambda _: "adapter", lambda: [])
    current = playback()
    player.active["sid"] = current
    current.values["time-pos"] = 3.0
    assert player.finite_ready("sid")
    current.finite_source_complete = False
    assert not player.finite_ready("sid")
    current.finite_source_complete = True
    current.values["time-pos"] = 9.0
    assert not player.finite_ready("sid")
    current.values["time-pos"] = float("nan")
    assert not player.finite_ready("sid")
    current.values["time-pos"] = True
    assert not player.finite_ready("sid")
