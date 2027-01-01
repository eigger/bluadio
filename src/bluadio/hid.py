"""HID input filtering, monotonic gesture timing, and single-input learning.

Never assembles text strings or stores keystroke history. Pointer coordinates
are always dropped. Learn results are routed exclusively to the requesting
WebSocket stream_id.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import uuid4

from .hid_evdev import (
    EV_ABS,
    EV_KEY,
    EV_REL,
    GAMEPAD_ABS_NAMES,
    KEY_NAMES,
    MEDIA_HID_CONTROLS,
    POINTER_REL_CODES,
    SCROLL_REL_CODE,
)

LONG_PRESS_S = 0.6
DOUBLE_PRESS_WINDOW_S = 0.35
DEFAULT_LEARN_TIMEOUT_S = 15.0
MIN_LEARN_TIMEOUT_S = 1.0
MAX_LEARN_TIMEOUT_S = 60.0
AXIS_DEADZONE = 0.15
AXIS_THRESHOLD = 0.10
AXIS_MIN_INTERVAL_S = 0.05
LEARN_AXIS_THRESHOLD = 0.50


@dataclass
class _KeyGesture:
    pressed: bool = False
    long_fired: bool = False
    waiting_double: bool = False
    long_deadline: float | None = None
    double_deadline: float | None = None
    double_active: bool = False


@dataclass
class _AxisState:
    last_value: float = 0.0
    last_emit_at: float = 0.0
    latched_nonzero: bool = False


@dataclass
class _LearnSession:
    learn_id: str
    device_id: str
    requester_stream_id: str
    expires_at: float
    timeout_s: float


@dataclass
class _DeviceHidState:
    connection_epoch: str | None = None
    gestures: dict[str, _KeyGesture] = field(default_factory=dict)
    pressed_plain: set[str] = field(default_factory=set)
    axes: dict[str, _AxisState] = field(default_factory=dict)
    learn: _LearnSession | None = None
    suppress_release_key: str | None = None
    motion_deadline: float | None = None
    dx: int = 0
    dy: int = 0

    def clear_motion(self) -> None:
        self.motion_deadline = None
        self.dx = self.dy = 0


def _normalize_axis(value: int, code: int, abs_range: tuple[int, int] | None) -> float:
    if abs_range is not None:
        lo, hi = abs_range
        if hi > lo:
            mid = (lo + hi) / 2.0
            half = (hi - lo) / 2.0
            norm = (value - mid) / half
            return max(-1.0, min(1.0, round(norm, 3)))
    if code in (16, 17):  # ABS_HAT0X / ABS_HAT0Y
        return max(-1.0, min(1.0, float(value)))
    return max(-1.0, min(1.0, round(value / 32767.0, 3)))


class HidManager:
    """Filters allowed HID controls, computes gestures, and manages learning."""

    def __init__(
        self,
        clock: Callable[[], float],
        emit_input: Callable[[str, dict], None],
        emit_learned: Callable[[str, str, dict], None],
    ) -> None:
        self.clock = clock
        self._emit_input = emit_input
        self._emit_learned = emit_learned
        self._states: dict[str, _DeviceHidState] = {}
        self._wake_task: asyncio.Task | None = None
        self._wake_deadline: float | None = None

    def _state(self, device_id: str) -> _DeviceHidState:
        st = self._states.get(device_id)
        if st is None:
            st = _DeviceHidState()
            self._states[device_id] = st
        return st

    def on_connected(self, device_id: str, connection_epoch: str) -> None:
        st = self._state(device_id)
        self._clear_runtime(st, cancel_learn_reason="disconnected", device_id=device_id)
        st.connection_epoch = connection_epoch

    def on_disconnected(self, device_id: str, *, reason: str = "disconnected") -> None:
        st = self._states.get(device_id)
        if st is None:
            return
        self._clear_runtime(st, cancel_learn_reason=reason, device_id=device_id)
        st.connection_epoch = None

    def on_unavailable(self, device_id: str) -> None:
        """Discard transient input state while retaining the Bluetooth epoch."""
        st = self._states.get(device_id)
        if st is not None:
            self._clear_runtime(
                st, cancel_learn_reason="disconnected", device_id=device_id
            )

    def forget(self, device_id: str) -> None:
        st = self._states.pop(device_id, None)
        if st is not None:
            self._clear_runtime(st, cancel_learn_reason="removed", device_id=device_id)

    def clear_motion_windows(self) -> None:
        """Keep movement before subscription out of a new client's stream."""
        for st in self._states.values():
            st.clear_motion()

    def clear_all_pressed(self) -> None:
        """Reset transient pressed states and pending gesture timers on stream drop."""
        for st in self._states.values():
            st.gestures.clear()
            st.pressed_plain.clear()
            st.axes.clear()
            st.clear_motion()

    def _clear_runtime(
        self,
        st: _DeviceHidState,
        *,
        cancel_learn_reason: str | None,
        device_id: str,
    ) -> None:
        st.gestures.clear()
        st.pressed_plain.clear()
        st.axes.clear()
        st.clear_motion()
        st.suppress_release_key = None
        if cancel_learn_reason is not None and st.learn is not None:
            session = st.learn
            st.learn = None
            self._emit_learned(
                session.requester_stream_id,
                device_id,
                {
                    "learn_id": session.learn_id,
                    "status": "cancelled",
                    "reason": cancel_learn_reason,
                    "control": None,
                    "action": None,
                    "connection_epoch": st.connection_epoch,
                },
            )

    def on_config_changed(
        self,
        device_id: str,
        *,
        enabled: bool,
        input_allowlist: list[str],
        gesture_controls: list[str],
    ) -> None:
        st = self._states.get(device_id)
        if st is None:
            return
        if not enabled:
            self._clear_runtime(st, cancel_learn_reason="disabled", device_id=device_id)
            return
        st.clear_motion()
        allow = set(input_allowlist)
        gset = set(gesture_controls)
        for ctrl in list(st.pressed_plain):
            if ctrl not in allow:
                st.pressed_plain.discard(ctrl)
        for ctrl in list(st.gestures):
            if ctrl not in allow or ctrl not in gset:
                st.gestures.pop(ctrl, None)
        for ctrl in list(st.axes):
            if ctrl not in allow:
                st.axes.pop(ctrl, None)

    def has_active_learn(self, device_id: str) -> bool:
        st = self._states.get(device_id)
        return st is not None and st.learn is not None

    def start_learn(
        self,
        device_id: str,
        *,
        requester_stream_id: str,
        timeout_s: float = DEFAULT_LEARN_TIMEOUT_S,
    ) -> dict:
        st = self._state(device_id)
        # Cancel any prior learn and clear active timers/pressed state before learning.
        self._clear_runtime(st, cancel_learn_reason="replaced", device_id=device_id)
        now = self.clock()
        session = _LearnSession(
            learn_id=str(uuid4()),
            device_id=device_id,
            requester_stream_id=requester_stream_id,
            expires_at=now + timeout_s,
            timeout_s=timeout_s,
        )
        st.learn = session
        self._schedule_wake()
        return {
            "learn_id": session.learn_id,
            "device_id": device_id,
            "status": "waiting",
            "timeout_s": timeout_s,
        }

    def cancel_learn(self, device_id: str, *, reason: str = "cancelled") -> dict | None:
        st = self._states.get(device_id)
        if st is None or st.learn is None:
            return None
        session = st.learn
        st.learn = None
        payload = {
            "learn_id": session.learn_id,
            "status": "cancelled",
            "reason": reason,
            "control": None,
            "action": None,
            "connection_epoch": st.connection_epoch,
        }
        self._emit_learned(session.requester_stream_id, device_id, payload)
        self._schedule_wake()
        return {
            "device_id": device_id,
            "learn_id": session.learn_id,
            "status": "cancelled",
        }

    def on_stream_closed(self, stream_id: str) -> None:
        for did, st in list(self._states.items()):
            if st.learn is not None and st.learn.requester_stream_id == stream_id:
                self.cancel_learn(did, reason="stream_closed")

    def _next_deadline(self) -> float | None:
        earliest: float | None = None
        for st in self._states.values():
            if st.motion_deadline is not None:
                earliest = (
                    st.motion_deadline
                    if earliest is None
                    else min(earliest, st.motion_deadline)
                )
            if st.learn is not None:
                earliest = (
                    st.learn.expires_at
                    if earliest is None
                    else min(earliest, st.learn.expires_at)
                )
            for g in st.gestures.values():
                for dl in (g.long_deadline, g.double_deadline):
                    if dl is not None:
                        earliest = dl if earliest is None else min(earliest, dl)
        return earliest

    def _schedule_wake(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        deadline = self._next_deadline()
        current = asyncio.current_task()
        if (
            self._wake_task is not None
            and not self._wake_task.done()
            and self._wake_task is not current
            and self._wake_deadline == deadline
        ):
            return
        if (
            self._wake_task is not None
            and self._wake_task is not current
            and not self._wake_task.done()
        ):
            self._wake_task.cancel()
        self._wake_deadline = deadline
        if deadline is None:
            self._wake_task = None
            return
        delay = max(0.0, deadline - self.clock())

        async def _wake() -> None:
            try:
                await asyncio.sleep(delay)
                self.tick()
            except asyncio.CancelledError:
                return

        self._wake_task = loop.create_task(_wake())

    def stop(self) -> None:
        if self._wake_task is not None and not self._wake_task.done():
            self._wake_task.cancel()
        self._wake_task = None
        self._wake_deadline = None
        for did, st in list(self._states.items()):
            self._clear_runtime(st, cancel_learn_reason="stopped", device_id=did)

    def tick(self) -> None:
        now = self.clock()
        for did, st in list(self._states.items()):
            if st.motion_deadline is not None and now >= st.motion_deadline:
                dx, dy = st.dx, st.dy
                st.clear_motion()
                if (dx or dy) and st.learn is None and st.connection_epoch:
                    self._emit_input(
                        did,
                        {
                            "control": "rel_motion",
                            "action": "move",
                            "value": {"dx": dx, "dy": dy},
                            "connection_epoch": st.connection_epoch,
                            "source": "hid",
                        },
                    )
            if st.learn is not None and now >= st.learn.expires_at:
                session = st.learn
                st.learn = None
                self._emit_learned(
                    session.requester_stream_id,
                    did,
                    {
                        "learn_id": session.learn_id,
                        "status": "expired",
                        "reason": "timeout",
                        "control": None,
                        "action": None,
                        "connection_epoch": st.connection_epoch,
                    },
                )
            if st.connection_epoch is None:
                continue
            for ctrl, g in list(st.gestures.items()):
                if g.pressed and not g.long_fired and g.long_deadline is not None:
                    if now >= g.long_deadline:
                        g.long_fired = True
                        g.long_deadline = None
                        self._emit_input(
                            did,
                            {
                                "control": ctrl,
                                "action": "long_press",
                                "value": None,
                                "connection_epoch": st.connection_epoch,
                                "source": "hid",
                            },
                        )
                if g.waiting_double and g.double_deadline is not None:
                    if now >= g.double_deadline:
                        g.waiting_double = False
                        g.double_deadline = None
                        st.gestures.pop(ctrl, None)
                        self._emit_input(
                            did,
                            {
                                "control": ctrl,
                                "action": "short_press",
                                "value": None,
                                "connection_epoch": st.connection_epoch,
                                "source": "hid",
                            },
                        )
        self._schedule_wake()

    def _finish_learn(
        self, device_id: str, st: _DeviceHidState, control: str, action: str
    ) -> None:
        session = st.learn
        if session is None:
            return
        st.learn = None
        self._emit_learned(
            session.requester_stream_id,
            device_id,
            {
                "learn_id": session.learn_id,
                "status": "captured",
                "reason": None,
                "control": control,
                "action": action,
                "connection_epoch": st.connection_epoch,
            },
        )
        self._schedule_wake()

    def handle_raw(
        self,
        device_id: str,
        *,
        connection_epoch: str | None,
        event_type: int,
        code: int,
        value: int,
        abs_range: tuple[int, int] | None = None,
        enabled: bool,
        input_allowlist: list[str],
        gesture_controls: list[str],
        media_input_source: str = "avrcp",
        avrcp_enabled: bool = False,
        pointer_interval_ms: int = 250,
    ) -> None:
        if not enabled:
            return
        st = self._states.get(device_id)
        if (
            st is None
            or st.connection_epoch is None
            or connection_epoch is None
            or connection_epoch != st.connection_epoch
        ):
            return

        if event_type == EV_REL and code in POINTER_REL_CODES:
            if (
                not value
                or st.learn is not None
                or "rel_motion" not in input_allowlist
                or type(pointer_interval_ms) is not int
                or not 100 <= pointer_interval_ms <= 5000
            ):
                return
            now = self.clock()
            if st.motion_deadline is not None and now >= st.motion_deadline:
                self.tick()
            if st.motion_deadline is None:
                st.motion_deadline = now + pointer_interval_ms / 1000
                self._schedule_wake()
            if code == 0:
                st.dx += value
            else:
                st.dy += value
            return

        now = self.clock()
        self.tick()

        if event_type == EV_KEY:
            control = KEY_NAMES.get(code)
            if control is None:
                return
            if st.learn is not None:
                if value == 1:
                    st.suppress_release_key = control
                    self._finish_learn(device_id, st, control, "press")
                return
            if st.suppress_release_key == control:
                if value == 0:
                    st.suppress_release_key = None
                return
            if control not in input_allowlist:
                return
            if (
                avrcp_enabled
                and media_input_source == "avrcp"
                and control in MEDIA_HID_CONTROLS
            ):
                return
            if control in gesture_controls:
                self._handle_gesture_key(device_id, st, control, value, now)
                return
            if value == 1:
                st.pressed_plain.add(control)
                action = "press"
            elif value == 0:
                st.pressed_plain.discard(control)
                action = "release"
            elif value == 2:
                action = "repeat"
            else:
                return
            self._emit_input(
                device_id,
                {
                    "control": control,
                    "action": action,
                    "value": None,
                    "connection_epoch": st.connection_epoch,
                    "source": "hid",
                },
            )
            return

        if event_type == EV_REL:
            if code != SCROLL_REL_CODE or value == 0:
                return
            action = "scroll_up" if value > 0 else "scroll_down"
            control = "rel_wheel"
            if st.learn is not None:
                self._finish_learn(device_id, st, control, action)
                return
            if control not in input_allowlist:
                return
            self._emit_input(
                device_id,
                {
                    "control": control,
                    "action": action,
                    "value": 1 if value > 0 else -1,
                    "connection_epoch": st.connection_epoch,
                    "source": "hid",
                },
            )
            return

        if event_type == EV_ABS:
            control_opt = GAMEPAD_ABS_NAMES.get(code)
            if control_opt is None:
                return
            control = control_opt
            norm = _normalize_axis(value, code, abs_range)
            if st.learn is not None:
                if abs(norm) >= LEARN_AXIS_THRESHOLD:
                    self._finish_learn(device_id, st, control, "axis")
                return
            if control not in input_allowlist:
                return
            axis = st.axes.get(control)
            if axis is None:
                axis = _AxisState()
                st.axes[control] = axis
            if abs(norm) < AXIS_DEADZONE:
                norm = 0.0
            if norm == 0.0:
                if not axis.latched_nonzero:
                    return
                axis.latched_nonzero = False
                axis.last_value = 0.0
                axis.last_emit_at = now
            else:
                if (
                    axis.latched_nonzero
                    and abs(norm - axis.last_value) < AXIS_THRESHOLD
                ):
                    return
                if (
                    axis.latched_nonzero
                    and now - axis.last_emit_at < AXIS_MIN_INTERVAL_S
                ):
                    return
                axis.latched_nonzero = True
                axis.last_value = norm
                axis.last_emit_at = now
            self._emit_input(
                device_id,
                {
                    "control": control,
                    "action": "axis",
                    "value": norm,
                    "connection_epoch": st.connection_epoch,
                    "source": "hid",
                },
            )

    def _handle_gesture_key(
        self,
        device_id: str,
        st: _DeviceHidState,
        control: str,
        value: int,
        now: float,
    ) -> None:
        g = st.gestures.get(control)
        if value == 1:
            if g is not None and g.pressed:
                return
            if g is not None and g.waiting_double:
                g.waiting_double = False
                g.double_deadline = None
                g.pressed = True
                g.double_active = True
                g.long_fired = False
                g.long_deadline = None
                self._emit_input(
                    device_id,
                    {
                        "control": control,
                        "action": "double_press",
                        "value": None,
                        "connection_epoch": st.connection_epoch,
                        "source": "hid",
                    },
                )
                self._schedule_wake()
                return
            g = _KeyGesture(
                pressed=True,
                long_fired=False,
                waiting_double=False,
                long_deadline=now + LONG_PRESS_S,
                double_deadline=None,
                double_active=False,
            )
            st.gestures[control] = g
            self._schedule_wake()
            return
        if value == 0:
            if g is None:
                return
            g.pressed = False
            g.long_deadline = None
            if g.double_active or g.long_fired:
                st.gestures.pop(control, None)
                self._schedule_wake()
                return
            # Wait for DOUBLE_PRESS_WINDOW_S before committing short_press.
            g.waiting_double = True
            g.double_deadline = now + DOUBLE_PRESS_WINDOW_S
            self._schedule_wake()
