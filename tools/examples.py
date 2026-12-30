"""Generate synthetic, independent API examples (not a playback script)."""

import json
from pathlib import Path
from uuid import UUID

(
    bridge,
    controller,
    speaker,
    route,
    lease,
    create,
    pair,
    command,
    scan,
    candidate,
    job,
    epoch,
    update,
) = [str(UUID(int=i, version=4)) for i in range(1, 14)]
key = "ab" * 32
device = {"device_key": key, "adapter_id": "adapter-demo"}
owner = dict(controller_id=controller, bridge_id=bridge, speaker_id=speaker, **device)
ref = {"lease_id": lease, "generation": 2}
active = dict(
    **owner,
    **ref,
    purpose="playback",
    route_id=route,
    status="active",
    ttl_s=15,
    termination_confirmed=False,
)
found = dict(
    **device,
    scan_id=scan,
    candidate_id=candidate,
    name="Demo",
    address_suffix="AB:CD",
    capability="a2dp_sink",
    expires_in_s=600,
    rssi=-52,
)
sp = dict(
    **device,
    speaker_id=speaker,
    route_id=route,
    bond_state="paired",
    name_revision=1,
    name="Demo",
    device_name="Demo",
    display_name=None,
    connection="disconnected",
    playback="idle",
    volume=0.5,
    muted=False,
    error_code=None,
    lease_id=None,
    generation=None,
    command_seq=None,
    position=None,
    duration=None,
    seekable=None,
)
base = {"bridge_id": bridge, "api_major": 1}
state = dict(
    **base,
    service_version="0.1.0.dev0",
    deployment="standalone",
    scopes=["control", "update"],
    capabilities=["self_update"],
    epoch=epoch,
    seq=0,
    adapters=[
        {
            "adapter_id": "adapter-demo",
            "powered": True,
            "transport": "unknown",
            "name": "Demo adapter",
            "available": True,
            "capacity": 1,
            "active_speaker_ids": [],
        }
    ],
    speakers=[sp],
    discovery_enabled=True,
    candidates=[],
    leases=[],
    maintenance=False,
)
origins = {"media_origins": ["https://ha.example"]}
cases = {}


def add(method, path, response=None, status=200, body=None, **extra):
    cases[method + " /v1/" + path] = dict(
        body=body, status=status, response=response, **extra
    )


add(
    "POST",
    "enroll",
    dict(**base, token="<token>", scopes=["control", "update"]),
    200,
    dict(
        code="<code>", controller_id=controller, device_key_secret="<secret>", **origins
    ),
)
add("DELETE", "session", status=204)
add("GET", "state", state)
add("GET", "events", status=101)
add("PUT", "media-origins", origins, 200, origins)
add("PUT", "discovery", {"enabled": True}, 200, {"enabled": True})
add("POST", "scans", {"scan_id": scan}, 202, {"adapter_id": "adapter-demo"})
add(
    "GET",
    "scans/{scan_id}",
    {"scan_id": scan, "status": "completed", "candidates": [found]},
)
add("DELETE", "scans/{scan_id}", status=204)
lp = "leases/{lease_id}"
add(
    "POST",
    "leases",
    active,
    201,
    dict(**owner, **ref, purpose="playback", route_id=route, request_id=create),
)
add("GET", lp, active)
add(
    "PUT",
    lp,
    active,
    200,
    {"controller_id": controller, "device_key": key, "generation": 2},
)
add(
    "DELETE",
    lp,
    dict(active, status="released", termination_confirmed=True, ttl_s=0),
    query={"device_key": key, "generation": 2},
)
add(
    "POST",
    "pairings",
    {"job_id": job},
    202,
    {
        "scan_id": scan,
        "candidate_id": candidate,
        "device_key": key,
        "speaker_id": speaker,
        "lease_id": str(UUID(int=14, version=4)),
        "generation": 1,
        "request_id": pair,
        "name_revision": 1,
    },
)
add(
    "GET",
    "pairings/{job_id}",
    {"status": "succeeded", "speaker_id": speaker, "route_id": route},
)
add("DELETE", "pairings/{job_id}", {"status": "cancelled"})
p = "speakers/{speaker_id}"
rename = {"name_revision": 2, "display_name": "Room"}
headers = {"If-Match": f'"{route}"'}
add("PATCH", p, dict(sp, **rename, name="Room"), 200, rename, headers=headers)
add("DELETE", p, {"unpair_status": "not_requested"}, headers=headers)
cmd = dict(**ref, command_seq=1, request_id=command)
add(
    "POST",
    p + "/commands",
    {"request_id": command},
    202,
    dict(**cmd, command="play_url", args={"url": "https://ha.example/audio.wav"}),
)
add(
    "GET",
    "requests/{request_id}",
    {"kind": "command", "status": "succeeded", "lease_id": lease, "error_code": None},
)
report = {
    "installed_version": state["service_version"],
    "deployment": "standalone",
    "latest_version": None,
    "supported_api_majors": [1],
    "release_url": None,
    "request_id": None,
    "status": "idle",
    "error_code": None,
    "checked_at": None,
    "check_error": None,
}
add("GET", "update", report)
add("POST", "update/check", report, 200, {})
add(
    "POST",
    "update",
    {"request_id": update},
    202,
    {"version": "0.1.0", "request_id": update},
)
events = [
    {"epoch": epoch, "seq": i, "type": t, "data": d}
    for i, (t, d) in enumerate(
        [
            ("snapshot", state),
            ("discovery.updated", found),
            ("discovery.expired", {"scan_id": scan, "candidate_id": candidate}),
            ("speaker.updated", cases["PATCH /v1/" + p]["response"]),
            ("command.finished", dict(**cmd, speaker_id=speaker, error_code=None)),
            ("speaker.removed", {"speaker_id": speaker, "route_id": route}),
            ("speaker.added", dict(sp, route_id=str(UUID(int=15, version=4)))),
        ]
    )
]
errors = [
    {"status": s, "response": {"error_code": e, "retryable": False}}
    for s, e in [
        (401, "unauthorized"),
        (403, "forbidden"),
        (404, "not_found"),
        (409, "busy"),
        (409, "candidate_expired"),
        (409, "lease_expired"),
        (409, "request_conflict"),
        (412, "route_mismatch"),
        (422, "invalid_argument"),
    ]
]
data = {
    "http": cases,
    "events": events,
    "gap": [events[0], events[2]],
    "errors": errors,
    "duplicate": {
        "replay": cases["POST /v1/" + p + "/commands"],
        "conflict": dict(
            cases["POST /v1/" + p + "/commands"]["body"], command="stop", args={}
        ),
    },
}
Path("tests/fixtures/v1.json").write_text(json.dumps(data, indent=2) + "\n")
