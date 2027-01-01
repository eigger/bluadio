"""Anonymous, read-only Bluetooth verification for the local doctor command."""

import asyncio
import shutil

from .graph import HFP_PROFILES, snapshot
from .profile_switch import is_a2dp_profile, profile_status

MAX_DEVICES = 64


async def bluetooth_diagnostics(manager, radio) -> dict:
    tools = {
        name: bool(shutil.which(executable))
        for name, executable in (
            ("pw_dump", "pw-dump"),
            ("wpctl", "wpctl"),
            ("pw_cat", "pw-cat"),
        )
    }
    graph = None
    if manager and manager._records and tools["pw_dump"]:
        try:
            async with asyncio.timeout(3):
                graph = await snapshot()
        except Exception:
            pass
    records = list(manager._records.values()) if manager else []
    rows = []
    for rec in records[:MAX_DEVICES]:
        volume = manager.avrcp.get_volume(rec.device_id)
        probe = getattr(radio, "can_write_device_volume", None)
        eligible = bool(probe and probe(rec.adapter_id, rec.address))
        profile, output_ready, input_ready = "unavailable", None, None
        if graph is not None:
            output_ready = input_ready = False
            root = getattr(radio, "paths", {}).get(rec.adapter_id)
            if root:
                try:
                    status = profile_status(graph, root, rec.address)
                except (KeyError, TypeError, AttributeError, ValueError):
                    status = {
                        "profile": None,
                        "output_ready": None,
                        "input_ready": None,
                    }
                raw_profile = status["profile"]
                profile = (
                    "a2dp"
                    if is_a2dp_profile(raw_profile)
                    else "hfp"
                    if raw_profile in HFP_PROFILES
                    else "other"
                    if raw_profile
                    else "unavailable"
                )
                output_ready = status["output_ready"]
                input_ready = status["input_ready"]
        transition = manager.profiles.get(rec.device_id).state
        capture = manager.audio_input.device_status(rec.device_id).get("state")
        rows.append(
            {
                "connected": bool(rec.connected),
                "volume": {
                    "supported": "avrcp" in rec.capabilities,
                    "enabled": "avrcp" in rec.enabled_features,
                    "transport_eligible": eligible,
                    "observed_volume_available": bool(volume.get("available")),
                    "observed_raw_volume": volume.get("raw_volume")
                    if volume.get("available")
                    else None,
                    "volume_axis": volume.get("volume_axis")
                    if volume.get("volume_axis") in ("mpv", "device")
                    else "unknown",
                },
                "headset": {
                    "input_supported": "audio_input" in rec.capabilities,
                    "input_enabled": "audio_input" in rec.enabled_features,
                    "switching_enabled": bool(rec.same_headset_switching),
                    "profile_backend_available": manager.profile_backend is not None,
                    "capture_backend_available": manager.audio_input_backend
                    is not None,
                    "profile": profile,
                    "output_ready": output_ready,
                    "input_ready": input_ready,
                    "transition": transition
                    if transition
                    in ("idle", "preparing", "capturing", "restoring", "restore_failed")
                    else "unknown",
                    "recovery_required": transition == "restore_failed",
                    "recovery_hint": (
                        "Reconnect the original headset and check its status before "
                        "requesting output recovery. Do not repeat an unconfirmed request."
                        if transition == "restore_failed"
                        else None
                    ),
                    "capture_state": capture
                    if capture in ("idle", "waiting", "capturing", "stopping")
                    else "unknown",
                },
            }
        )
    return {
        "graph_available": graph is not None,
        "tools": tools,
        "device_count": len(records),
        "devices_truncated": len(records) > MAX_DEVICES,
        "devices": rows,
    }
