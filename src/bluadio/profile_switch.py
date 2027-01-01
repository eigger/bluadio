"""Same-headset A2DP <-> HFP profile transition state machine and PipeWire backend (S-D9).

Switching requires per-device permission and a confirmed playback pause.
Restore failures never route audio to another speaker and never auto-resume
music playback or voice commands.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass

from .graph import DEVICE, HFP_PROFILES, Graph, snapshot
from .host import environment
from .ledger import Fault

PROFILE_TRANSITIONS = (
    "idle",
    "preparing",
    "capturing",
    "restoring",
    "restore_failed",
)
A2DP_PROFILE = "a2dp-sink"
HFP_PROFILE = "headset-head-unit"
SWITCH_TIMEOUT_S = 5.0
POLL_INTERVAL_S = 0.2
RESTORE_RECOVERY = (
    "Output profile could not be restored. Reconnect the original headset "
    "and call POST /v1/devices/{id}/restore-output."
)


def is_a2dp_profile(profile: object) -> bool:
    return isinstance(profile, str) and (
        profile in (A2DP_PROFILE, "a2dp-auto-prefer-quality")
        or profile.startswith(A2DP_PROFILE + "-")
    )


def _find_card(graph: Graph, root: str, address: str) -> tuple[int, dict] | None:
    target = address.upper()
    matches: list[tuple[int, dict]] = []
    for obj_id, obj in graph.objects.items():
        if obj.get("type") != DEVICE:
            continue
        info = obj.get("info") or {}
        props = info.get("props") or {}
        path = str(props.get("api.bluez5.path", ""))
        addr = str(props.get("api.bluez5.address", "")).upper()
        if path.startswith(root + "/") and (addr == target or not addr):
            if addr == target or path.lower().endswith(
                "dev_" + target.lower().replace(":", "_")
            ):
                matches.append((obj_id, info))
    return matches[0] if len(matches) == 1 else None


def _active_profile_name(info: dict) -> str | None:
    params = info.get("params") or {}
    profs = params.get("Profile")
    if isinstance(profs, list) and profs and isinstance(profs[0], dict):
        name = profs[0].get("name")
        if isinstance(name, str) and name:
            return name
    return None


_HFP_PREFERENCE = (
    "headset-head-unit-lc3-swb",
    "headset-head-unit-msbc",
    "headset-head-unit",
    "headset-head-unit-cvsd",
)


def _find_profile_index(info: dict, target_profile: str) -> int | None:
    params = info.get("params") or {}
    enum_profiles = params.get("EnumProfile")
    if not isinstance(enum_profiles, list):
        return None
    want_hfp = target_profile in HFP_PROFILES
    available: dict[str, int] = {}
    for entry in enum_profiles:
        if not isinstance(entry, dict):
            continue
        if entry.get("available") == "no":
            continue
        name = entry.get("name")
        idx = entry.get("index")
        if not isinstance(name, str) or type(idx) is not int:
            continue
        if name == target_profile:
            return idx
        available.setdefault(name, idx)
    if want_hfp:
        for pref in _HFP_PREFERENCE:
            if pref in available:
                return available[pref]
        for name, idx in available.items():
            if name in HFP_PROFILES:
                return idx
    return None


def profile_status(graph: Graph, root: str, address: str) -> dict:
    sink = graph.sink(root, address)
    source = graph.source(root, address)
    card = _find_card(graph, root, address)
    prof = _active_profile_name(card[1]) if card is not None else None
    if prof is None and source is not None:
        prof = source.profile
    return {
        "profile": prof,
        "output_ready": is_a2dp_profile(prof)
        and sink is not None
        and card is not None
        and sink.device == card[0],
        "input_ready": source is not None,
    }


class PipeWireProfileBackend:
    """Switches a single approved BlueZ PipeWire card profile via wpctl."""

    def __init__(self, adapter_path: Callable[[str], str | None]) -> None:
        self._adapter_path = adapter_path

    async def current_profile(self, adapter_id: str, address: str) -> dict:
        root = self._adapter_path(adapter_id)
        if not root:
            return {"profile": None, "output_ready": False, "input_ready": False}
        try:
            async with asyncio.timeout(2):
                graph = await snapshot()
        except Exception:
            return {"profile": None, "output_ready": False, "input_ready": False}
        return profile_status(graph, root, address)

    async def switch_profile(
        self,
        adapter_id: str,
        address: str,
        target_profile: str,
        *,
        valid: Callable[[], bool],
    ) -> dict:
        if not valid():
            raise Fault("cancelled", 409)
        root = self._adapter_path(adapter_id)
        if not root:
            raise Fault("adapter_unavailable", 409)
        graph = await snapshot()
        card = _find_card(graph, root, address)
        if card is None:
            raise Fault("profile_switch_failed", 409)
        card_id, card_info = card
        profile_index = _find_profile_index(card_info, target_profile)
        if profile_index is None:
            raise Fault("profile_switch_failed", 409)
        if not valid():
            raise Fault("cancelled", 409)
        proc = await asyncio.create_subprocess_exec(
            "wpctl",
            "set-profile",
            str(card_id),
            str(profile_index),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            env=environment(),
        )
        try:
            rc = await asyncio.wait_for(proc.wait(), timeout=SWITCH_TIMEOUT_S)
        except TimeoutError:
            if proc.returncode is None:
                proc.kill()
                await asyncio.wait_for(proc.wait(), timeout=2)
            raise Fault(
                "outcome_unknown",
                409,
                recovery="Profile switch timed out. Inspect device state and retry restore-output if needed.",
            ) from None
        except BaseException:
            if proc.returncode is None:
                proc.kill()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2)
                except (TimeoutError, ProcessLookupError):
                    pass
            raise
        if rc != 0:
            raise Fault("profile_switch_failed", 409)
        deadline = asyncio.get_running_loop().time() + SWITCH_TIMEOUT_S
        want_hfp = target_profile in HFP_PROFILES
        while asyncio.get_running_loop().time() < deadline:
            if not valid():
                raise Fault("cancelled", 409)
            cur = await self.current_profile(adapter_id, address)
            if want_hfp and cur["input_ready"]:
                return cur
            if not want_hfp and cur["output_ready"]:
                return cur
            await asyncio.sleep(POLL_INTERVAL_S)
        raise Fault("profile_switch_failed", 409)


@dataclass
class TransitionState:
    state: str = "idle"
    changed_profile: bool = False
    original_profile: str | None = None
    output_ready: bool = False
    expected_a2dp_disappearance: bool = False
    last_error: str | None = None
    recovery: str | None = None
    session_id: str | None = None
    needs_reconcile: bool = False


class ProfileTransitionManager:
    """Tracks per-device D9 profile transition state and restart reconciliation."""

    def __init__(self) -> None:
        self._states: dict[str, TransitionState] = {}

    def get(self, device_id: str) -> TransitionState:
        st = self._states.get(device_id)
        if st is None:
            st = TransitionState()
            self._states[device_id] = st
        return st

    def load(self, device_id: str, body: dict) -> None:
        raw_state = body.get("profile_transition", "idle")
        if raw_state not in PROFILE_TRANSITIONS:
            raw_state = "idle"
        changed = bool(body.get("transition_changed_profile", False))
        orig = body.get("transition_original_profile")
        orig_str = orig if isinstance(orig, str) and orig else None
        needs_rec = (
            raw_state
            in (
                "preparing",
                "capturing",
                "restoring",
                "restore_failed",
            )
            or changed
        )
        self._states[device_id] = TransitionState(
            state=raw_state,
            changed_profile=changed,
            original_profile=orig_str,
            output_ready=bool(body.get("output_ready", False)) and raw_state == "idle",
            expected_a2dp_disappearance=False,
            last_error=body.get("transition_error")
            if isinstance(body.get("transition_error"), str)
            else None,
            recovery=RESTORE_RECOVERY.format(id=device_id)
            if raw_state == "restore_failed"
            else None,
            session_id=None,
            needs_reconcile=needs_rec,
        )

    def serialize(self, device_id: str) -> dict:
        st = self.get(device_id)
        return {
            "profile_transition": st.state,
            "output_ready": st.output_ready,
            "transition_changed_profile": st.changed_profile,
            "transition_original_profile": st.original_profile,
            "transition_error": st.last_error,
        }

    def is_transitioning(self, device_id: str) -> bool:
        st = self._states.get(device_id)
        return st is not None and st.state in ("preparing", "capturing", "restoring")

    def begin_prepare(self, device_id: str) -> TransitionState:
        st = self.get(device_id)
        if st.state == "restore_failed":
            raise Fault(
                "restore_failed",
                409,
                recovery=RESTORE_RECOVERY.format(id=device_id),
            )
        if st.state != "idle":
            raise Fault("busy", 409)
        st.state = "preparing"
        st.output_ready = False
        st.expected_a2dp_disappearance = True
        st.changed_profile = False
        st.original_profile = None
        st.last_error = None
        st.recovery = None
        st.session_id = None
        st.needs_reconcile = False
        return st

    def mark_profile_switched(
        self,
        device_id: str,
        *,
        changed: bool,
        original_profile: str | None,
    ) -> TransitionState:
        st = self.get(device_id)
        st.changed_profile = changed
        st.original_profile = original_profile or A2DP_PROFILE
        return st

    def bind_session(self, device_id: str, session_id: str) -> None:
        self.get(device_id).session_id = session_id

    def mark_capturing(self, device_id: str, session_id: str) -> TransitionState:
        st = self.get(device_id)
        if st.state == "preparing":
            st.state = "capturing"
            st.session_id = session_id
            st.output_ready = False
        return st

    def mark_restoring(self, device_id: str) -> TransitionState:
        st = self.get(device_id)
        st.state = "restoring"
        st.output_ready = False
        st.expected_a2dp_disappearance = True
        st.session_id = None
        return st

    def mark_restored(self, device_id: str, *, output_ready: bool) -> TransitionState:
        st = self.get(device_id)
        st.state = "idle"
        st.changed_profile = False
        st.original_profile = None
        st.output_ready = output_ready
        st.expected_a2dp_disappearance = False
        st.last_error = None
        st.recovery = None
        st.session_id = None
        st.needs_reconcile = False
        return st

    def mark_restore_failed(
        self, device_id: str, *, error_code: str = "output_restore_failed"
    ) -> TransitionState:
        st = self.get(device_id)
        st.state = "restore_failed"
        st.output_ready = False
        st.expected_a2dp_disappearance = False
        st.last_error = error_code
        st.recovery = RESTORE_RECOVERY.format(id=device_id)
        st.session_id = None
        st.needs_reconcile = False
        return st

    def reset_idle(
        self, device_id: str, *, output_ready: bool = False
    ) -> TransitionState:
        st = self.get(device_id)
        st.state = "idle"
        st.changed_profile = False
        st.original_profile = None
        st.output_ready = output_ready
        st.expected_a2dp_disappearance = False
        st.last_error = None
        st.recovery = None
        st.session_id = None
        st.needs_reconcile = False
        return st

    def reconcile_after_restart(
        self,
        device_id: str,
        *,
        connected: bool,
        output_ready: bool,
    ) -> TransitionState:
        """Reconcile persisted state with actual profile without reviving any session."""
        st = self.get(device_id)
        was_dirty = st.needs_reconcile or st.changed_profile or st.state != "idle"
        st.needs_reconcile = False
        st.expected_a2dp_disappearance = False
        st.session_id = None
        if not was_dirty:
            st.output_ready = bool(connected and output_ready)
            return st
        if connected and output_ready:
            return self.mark_restored(device_id, output_ready=True)
        return self.mark_restore_failed(device_id, error_code="output_restore_failed")

    def forget(self, device_id: str) -> None:
        self._states.pop(device_id, None)
