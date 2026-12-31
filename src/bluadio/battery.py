"""Passive BlueZ Battery1 state tracking scoped to connection_epoch.

Never initiates connections or GATT polling. Preserves 0% as a valid reading
and rejects stale reports from earlier connections or snapshots.
"""

from dataclasses import dataclass


@dataclass
class _BatteryState:
    percentage: int | None = None
    source: str | None = None
    available: bool = False
    connection_epoch: str | None = None
    last_seq: int = 0

    def public(self) -> dict:
        return {
            "percentage": self.percentage,
            "source": self.source,
            "available": self.available,
            "connection_epoch": self.connection_epoch,
        }


class BatteryMonitor:
    """Tracks per-device battery readings without extra radio traffic."""

    def __init__(self) -> None:
        self._states: dict[str, _BatteryState] = {}

    def on_connected(self, device_id: str, connection_epoch: str) -> None:
        """Reset battery state when a new connection epoch starts."""
        prev = self._states.get(device_id)
        last_seq = prev.last_seq if prev else 0
        self._states[device_id] = _BatteryState(
            percentage=None,
            source=None,
            available=False,
            connection_epoch=connection_epoch,
            last_seq=last_seq,
        )

    def on_disconnected(self, device_id: str) -> dict | None:
        """Invalidate battery state on disconnect; return payload if changed."""
        state = self._states.get(device_id)
        if state is None:
            return None
        changed = state.available or state.percentage is not None
        state.percentage = None
        state.source = None
        state.available = False
        state.connection_epoch = None
        return state.public() if changed else None

    def on_bluez_restarted(self) -> list[tuple[str, dict]]:
        """Invalidate all tracked battery readings after a BlueZ restart."""
        updates: list[tuple[str, dict]] = []
        for device_id, state in self._states.items():
            changed = state.available or state.percentage is not None
            state.percentage = None
            state.source = None
            state.available = False
            state.connection_epoch = None
            if changed:
                updates.append((device_id, state.public()))
        return updates

    def observe(
        self,
        device_id: str,
        *,
        connection_epoch: str | None,
        percentage: object,
        source: str | None,
        available: bool,
        signal_seq: int,
        from_snapshot: bool = False,
    ) -> dict | None:
        """Apply a battery observation if epoch and freshness match.

        Returns the updated public dict when the visible battery state changed,
        otherwise ``None``.
        """
        state = self._states.get(device_id)
        if (
            state is None
            or state.connection_epoch is None
            or connection_epoch is None
            or connection_epoch != state.connection_epoch
        ):
            return None
        if from_snapshot and signal_seq < state.last_seq:
            return None
        if available and percentage is not None:
            # bool is a subclass of int; reject booleans explicitly.
            if type(percentage) is not int or not 0 <= percentage <= 100:
                return None
            pct: int | None = percentage
            src: str | None = (
                source if isinstance(source, str) and source else "bluez_battery1"
            )
            avail = True
        else:
            pct = None
            src = None
            avail = False
        if signal_seq > state.last_seq:
            state.last_seq = signal_seq
        if (
            state.percentage == pct
            and state.source == src
            and state.available == avail
            and state.connection_epoch == connection_epoch
        ):
            return None
        state.percentage = pct
        state.source = src
        state.available = avail
        return state.public()

    def get(self, device_id: str) -> dict:
        state = self._states.get(device_id)
        if state is None:
            return {
                "percentage": None,
                "source": None,
                "available": False,
                "connection_epoch": None,
            }
        return state.public()

    def forget(self, device_id: str) -> None:
        self._states.pop(device_id, None)
