"""AVRCP command attribution (D3) and MediaTransport1 volume tracking (D4).

Pure-Python state machine with zero direct radio or MPV execution.
Each volume command adjusts only the selected gain.
"""

import math
from dataclasses import dataclass

from .ledger import Fault

AVRCP_COMMANDS = ("play", "pause", "play_pause", "stop", "next", "previous")
MEDIA_INPUT_SOURCES = ("avrcp", "hid", "none")
AVRCP_MAX_RAW = 127
MPRIS_TO_COMMAND = {
    "Play": "play",
    "Pause": "pause",
    "PlayPause": "play_pause",
    "Stop": "stop",
    "Next": "next",
    "Previous": "previous",
}


def quantize_volume(volume: float) -> int:
    """Convert normalized 0.0..1.0 volume to BlueZ 0..127 uint16 steps."""
    value = float(volume)
    if not math.isfinite(value):
        raise Fault("invalid_argument", 422)
    clamped = min(1.0, max(0.0, value))
    return round(clamped * AVRCP_MAX_RAW)


def normalize_volume(raw: int) -> float:
    """Convert BlueZ 0..127 step value to normalized 0.0..1.0 float."""
    return round(raw / AVRCP_MAX_RAW, 4)


@dataclass
class _AttributionState:
    status: str = "unknown"  # "unknown" | "ambiguous" | "verified"
    reason: str | None = "awaiting_verification"


@dataclass
class _VolumeState:
    raw_volume: int | None = None
    volume: float | None = None
    muted: bool | None = None
    available: bool = False
    connection_epoch: str | None = None
    last_seq: int = 0
    target_raw: int | None = None
    target_muted: bool | None = None
    pending_echo: bool = False
    write_enabled: bool = False
    volume_axis: str = "mpv"
    needs_requery: bool = False

    def public(self) -> dict:
        return {
            "volume": self.volume,
            "raw_volume": self.raw_volume,
            "muted": self.muted,
            "available": self.available,
            "write_enabled": self.write_enabled,
            "volume_axis": self.volume_axis,
            "connection_epoch": self.connection_epoch,
        }


class AvrcpManager:
    """Tracks per-device AVRCP attribution and absolute volume without extra writes."""

    def __init__(self) -> None:
        self._attribution: dict[str, _AttributionState] = {}
        self._volumes: dict[str, _VolumeState] = {}

    def on_connected(self, device_id: str, connection_epoch: str) -> None:
        """Reset attribution and volume tracking for a new connection epoch."""
        self._attribution[device_id] = _AttributionState(
            status="unknown", reason="awaiting_verification"
        )
        prev = self._volumes.get(device_id)
        last_seq = prev.last_seq if prev else 0
        self._volumes[device_id] = _VolumeState(
            raw_volume=None,
            volume=None,
            muted=None,
            available=False,
            connection_epoch=connection_epoch,
            last_seq=last_seq,
        )

    def on_disconnected(self, device_id: str) -> dict | None:
        """Invalidate attribution and volume on disconnect; return payload if changed."""
        self._attribution[device_id] = _AttributionState(
            status="unknown", reason="disconnected"
        )
        state = self._volumes.get(device_id)
        if state is None:
            return None
        changed = (
            state.available or state.raw_volume is not None or state.muted is not None
        )
        state.raw_volume = None
        state.volume = None
        state.muted = None
        state.available = False
        state.connection_epoch = None
        state.write_enabled = False
        state.volume_axis = "mpv"
        state.target_raw = None
        state.target_muted = None
        state.pending_echo = False
        state.needs_requery = False
        return state.public() if changed else None

    def on_bluez_restarted(self) -> list[tuple[str, dict]]:
        """Invalidate all tracked attribution and volume states after BlueZ restart."""
        for did in list(self._attribution):
            self._attribution[did] = _AttributionState(
                status="unknown", reason="bluez_restarted"
            )
        updates: list[tuple[str, dict]] = []
        for did, state in self._volumes.items():
            changed = (
                state.available
                or state.raw_volume is not None
                or state.muted is not None
            )
            state.raw_volume = None
            state.volume = None
            state.muted = None
            state.available = False
            state.connection_epoch = None
            state.write_enabled = False
            state.volume_axis = "mpv"
            state.target_raw = None
            state.target_muted = None
            state.pending_echo = False
            state.needs_requery = False
            if changed:
                updates.append((did, state.public()))
        return updates

    def forget(self, device_id: str) -> None:
        self._attribution.pop(device_id, None)
        self._volumes.pop(device_id, None)

    def set_attribution(self, device_id: str, status: str, reason: str | None) -> bool:
        """Update diagnostic attribution status; returns True if changed."""
        prev = self._attribution.get(device_id)
        if prev is not None and prev.status == status and prev.reason == reason:
            return False
        self._attribution[device_id] = _AttributionState(status=status, reason=reason)
        return True

    def get_attribution(self, device_id: str) -> tuple[str, str | None]:
        state = self._attribution.get(device_id)
        if state is None:
            return ("unknown", "awaiting_verification")
        return (state.status, state.reason)

    def get_volume(self, device_id: str) -> dict:
        state = self._volumes.get(device_id)
        if state is None:
            return _VolumeState().public()
        return state.public()

    def handle_command(
        self,
        device_id: str | None,
        *,
        command: str,
        connection_epoch: str | None,
        verified_source: bool,
        session_player_conflict: bool = False,
        multiple_candidates: bool = False,
        media_input_source: str = "avrcp",
        enabled: bool = True,
    ) -> tuple[dict | None, bool]:
        """Validate and attribute an AVRCP command strictly.

        Never infers sender from recency, last playing device, or single player.
        Returns ``(event_payload_or_none, attribution_changed)``.
        """
        if command not in AVRCP_COMMANDS:
            return None, False
        if device_id is None or not enabled:
            return None, False
        if media_input_source != "avrcp":
            reason = "hid_media_owner" if media_input_source == "hid" else "disabled"
            return None, self.set_attribution(device_id, "unknown", reason)
        if session_player_conflict:
            return None, self.set_attribution(
                device_id, "ambiguous", "session_player_conflict"
            )
        if multiple_candidates:
            return None, self.set_attribution(
                device_id, "ambiguous", "multiple_devices"
            )
        if not verified_source:
            return None, self.set_attribution(
                device_id, "unknown", "no_device_attribution"
            )
        vol = self._volumes.get(device_id)
        if (
            vol is None
            or vol.connection_epoch is None
            or connection_epoch is None
            or connection_epoch != vol.connection_epoch
        ):
            return None, False
        changed = self.set_attribution(device_id, "verified", None)
        return (
            {
                "command": command,
                "connection_epoch": connection_epoch,
                "input_attribution": "verified",
            },
            changed,
        )

    def record_outgoing_target(
        self,
        device_id: str,
        *,
        connection_epoch: str | None,
        volume: float | None = None,
        muted: bool | None = None,
    ) -> None:
        """Record an outgoing volume/mute target for quantized echo matching."""
        state = self._volumes.get(device_id)
        if (
            state is None
            or state.connection_epoch is None
            or connection_epoch is None
            or connection_epoch != state.connection_epoch
        ):
            return
        if volume is None and muted is None:
            return
        state.target_raw = quantize_volume(volume) if volume is not None else None
        state.target_muted = muted if type(muted) is bool else None
        state.pending_echo = True

    def observe_volume(
        self,
        device_id: str,
        *,
        connection_epoch: str | None,
        raw_volume: object,
        muted: object = None,
        available: bool,
        signal_seq: int,
        from_snapshot: bool = False,
    ) -> tuple[dict | None, bool]:
        """Apply a MediaTransport1 volume/mute report with strict epoch & echo guards.

        Returns ``(event_payload_or_none, needs_requery)``.
        """
        state = self._volumes.get(device_id)
        if (
            state is None
            or state.connection_epoch is None
            or connection_epoch is None
            or connection_epoch != state.connection_epoch
        ):
            return None, False
        if signal_seq < state.last_seq:
            return None, False
        if muted is not None and type(muted) is not bool:
            return None, False
        mute_val: bool | None = muted

        if available and raw_volume is not None:
            # bool is a subclass of int; reject booleans explicitly.
            if type(raw_volume) is not int or not 0 <= raw_volume <= AVRCP_MAX_RAW:
                return None, False
            raw: int | None = raw_volume
            norm: float | None = normalize_volume(raw_volume)
            avail = True
        elif available and mute_val is not None:
            # Mute-only change preserves last known raw volume.
            raw = state.raw_volume
            norm = state.volume
            avail = True
        else:
            raw = None
            norm = None
            avail = False

        if signal_seq > state.last_seq:
            state.last_seq = signal_seq

        if state.pending_echo:
            if not avail:
                state.pending_echo = False
                state.target_raw = None
                state.target_muted = None
            else:
                if state.target_raw is not None and state.target_muted is not None:
                    is_echo = raw == state.target_raw and (
                        mute_val is not None and mute_val == state.target_muted
                    )
                elif state.target_raw is not None:
                    # Volume-only write: an independent mute change is NOT an echo.
                    is_echo = raw == state.target_raw and (
                        mute_val is None or mute_val == state.muted
                    )
                elif state.target_muted is not None:
                    # Mute-only write: an independent volume change is NOT an echo.
                    is_echo = (
                        mute_val is not None and mute_val == state.target_muted
                    ) and (raw == state.raw_volume)
                else:
                    is_echo = False
                state.pending_echo = False
                state.target_raw = None
                state.target_muted = None
                if is_echo:
                    state.raw_volume = raw
                    state.volume = norm
                    if mute_val is not None:
                        state.muted = mute_val
                    state.available = True
                    return None, False
                # Physical button or concurrent change differed from target: never drop.
                state.raw_volume = raw
                state.volume = norm
                if mute_val is not None:
                    state.muted = mute_val
                state.available = True
                return (
                    {
                        **state.public(),
                        "source": "bluez_media_transport1",
                        "echo": False,
                    },
                    False,
                )

        next_muted = mute_val if mute_val is not None else state.muted
        if (
            state.raw_volume == raw
            and state.muted == next_muted
            and state.available == avail
        ):
            return None, False
        state.raw_volume = raw
        state.volume = norm
        state.muted = next_muted
        state.available = avail
        return (
            {
                **state.public(),
                "source": "bluez_media_transport1",
                "echo": False,
            },
            False,
        )

    def set_write_support(self, device_id: str, supported: bool) -> None:
        state = self._volumes.get(device_id)
        if state is not None:
            state.write_enabled = (
                supported and state.available and state.raw_volume is not None
            )
            if not state.write_enabled:
                state.volume_axis = "mpv"

    def mark_mpv(self, device_id: str) -> None:
        state = self._volumes.get(device_id)
        if state is not None:
            state.volume_axis = "mpv"

    def finish_write(self, device_id: str, epoch: str, actual: int | None) -> None:
        """Settle a single write, without replacing a newer physical report."""
        state = self._volumes.get(device_id)
        if state is None or state.connection_epoch != epoch:
            return
        if actual is not None and state.available:
            if state.pending_echo:
                state.raw_volume = actual
                state.volume = normalize_volume(actual)
            state.volume_axis = "device"
        state.pending_echo = False
        state.target_raw = None
        state.target_muted = None

    def can_switch_axis(
        self,
        device_id: str,
        *,
        target_axis: str,
        effective_volume_preserved: bool,
    ) -> None:
        """Guard switching control axis from MPV software gain to device absolute volume."""
        if target_axis not in ("mpv", "device"):
            raise Fault("invalid_argument", 422)
        if target_axis == "mpv":
            return
        state = self._volumes.get(device_id)
        if state is None or not state.write_enabled or not effective_volume_preserved:
            raise Fault(
                "volume_axis_locked",
                409,
                recovery=(
                    "Use an active Bluetooth output with AVRCP volume support or select MPV."
                ),
            )
