"""Shared device discovery. The candidate list never exposes a remote address."""

import asyncio
import hmac
import inspect
import math
import re
from collections.abc import Callable
from functools import partial
from typing import Any, cast
from uuid import uuid4

from .bluez import AUDIO_INPUT_UUIDS, AVRCP_UUIDS, BATTERY_SERVICE, HID_UUIDS, SINK
from .ledger import Fault, require
from .runtime import Bluetooth, Session


def device_key(secret: bytes, address: str) -> str:
    require(re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", address))
    return hmac.digest(secret, bytes.fromhex(address.replace(":", "")), "sha256").hex()


class Scans:
    def __init__(
        self,
        bridge_id: str,
        radio: Bluetooth,
        clock: Callable[[], float],
        session: Callable[[], Session | None],
        emit: Callable[[str, dict], None],
    ):
        self.bridge_id = bridge_id
        self.radio = radio
        self.clock = clock
        self.session = session
        self.emit = emit
        self.adapters: dict[str, dict] = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.scans: dict[str, dict] = {}
        self.found: dict[str, dict] = {}
        self.audio_allowed: Callable[[str], bool] | None = None

    def available(self) -> set[str]:
        return {
            a
            for a, v in self.adapters.items()
            if v["available"]
            and (
                a.startswith("pw-")
                or self.audio_allowed is None
                or self.audio_allowed(a)
            )
        }

    def radios(self) -> set[str]:
        return {a for a in self.available() if not a.startswith("pw-")}

    def public(self, c: dict) -> dict:
        return dict(
            c["data"], expires_in_s=max(0, math.ceil(c["expires"] - self.clock()))
        )

    def observe(self, a: str, obs: dict, *, only: str | None = None) -> None:
        session = self.session()
        if not session or not session.token_hash or a not in self.available():
            return
        wired = a.startswith("pw-")
        is_audio = bool(obs.get("sink") or obs.get("audio"))
        matching = [
            (sid, s)
            for sid, s in self.scans.items()
            if (only is None or sid == only) and a in s["running"]
        ]
        if not matching:
            return
        address = a if wired else obs["address"].upper()
        device = (
            hmac.digest(
                session.secret, f"{self.bridge_id}/{a}".encode(), "sha256"
            ).hex()
            if wired
            else device_key(session.secret, address)
        )
        uuids = [str(u).lower() for u in obs.get("uuids", [])]
        detected: list[str] = []
        if obs.get("sink") or SINK in uuids:
            detected.append("audio_output")
        if obs.get("battery") or BATTERY_SERVICE in uuids:
            detected.append("battery")
        if any(u in AVRCP_UUIDS for u in uuids):
            detected.append("avrcp")
        if obs.get("hid") or any(u in HID_UUIDS for u in uuids):
            detected.append("hid_input")
        if any(u in AUDIO_INPUT_UUIDS for u in uuids):
            detected.append("audio_input")
        for sid, s in matching:
            scope = s.get("scope", "audio")
            if scope == "audio" and not is_audio:
                continue
            if scope == "devices" and wired:
                continue
            cid = s["ids"].setdefault((a, device), str(uuid4()))
            previous = self.found.get(cid, {}).get("data", {})
            if scope == "devices":
                capability = "a2dp_sink" if obs.get("sink") else "bluetooth_device"
            else:
                capability = "a2dp_sink" if obs.get("sink") else "unknown"
            data = {
                "scan_id": sid,
                "candidate_id": cid,
                "device_key": device,
                "adapter_id": a,
                "name": obs.get("name") or "Bluetooth",
                "address_suffix": address[-5:],
                "capability": capability,
            }
            if scope == "devices":
                merged = sorted(
                    set(previous.get("detected_capabilities", [])) | set(detected)
                )
                data["detected_capabilities"] = merged
            if wired:
                data.update(
                    capability="local_output",
                    output_type=self.adapters[a]["output_type"],
                    address_suffix=device[-5:],
                )
            if obs.get("paired") or previous.get("paired"):
                data["paired"] = True
            if "rssi" in obs:
                data["rssi"] = obs["rssi"]
            c = {"data": data, "address": address, "expires": self.clock() + 600}
            self.found[cid] = c
            self.emit("discovery.updated", self.public(c))

    def expire(self, cid: str) -> None:
        c = self.found.pop(cid)
        self.emit(
            "discovery.expired", {"scan_id": c["data"]["scan_id"], "candidate_id": cid}
        )

    def candidate(self, b: dict, lease: dict) -> str:
        c = self.found.get(b["candidate_id"])
        if not c or c["expires"] <= self.clock():
            raise Fault("candidate_expired")
        d = c["data"]
        require(
            d["scan_id"] == b["scan_id"]
            and d["adapter_id"] == lease["adapter_id"]
            and d["device_key"] == b["device_key"] == lease["device_key"]
            and b["speaker_id"] == lease["speaker_id"],
            "candidate_expired",
            409,
        )
        return c["address"]

    def candidate_device(self, b: dict) -> tuple[str, dict]:
        c = self.found.get(b["candidate_id"])
        if not c or c["expires"] <= self.clock():
            raise Fault("candidate_expired")
        d = c["data"]
        require(
            d["scan_id"] == b["scan_id"]
            and d["adapter_id"] == b["adapter_id"]
            and d["device_key"] == b["device_key"],
            "candidate_expired",
            409,
        )
        return c["address"], dict(d)

    async def run(self, a: str, *, include_all: bool = False) -> None:
        try:
            async with asyncio.timeout(30):
                scan_fn = self.radio.scan
                params = inspect.signature(scan_fn).parameters
                if include_all and "include_all" in params:
                    await cast(Any, scan_fn)(
                        a,
                        lambda observation: self.observe(a, observation),
                        include_all=True,
                    )
                else:
                    await scan_fn(a, lambda observation: self.observe(a, observation))
        except TimeoutError:
            pass
        except Exception:
            for s in self.scans.values():
                if a in s["running"]:
                    s["failed"] = True
        finally:
            for s in self.scans.values():
                s["running"].discard(a)
            self.tasks.pop(a, None)

    def _sync_include_all(self, a: str) -> None:
        if a in self.tasks and hasattr(self.radio, "set_scan_include_all"):
            need = any(
                s.get("scope") == "devices" and a in s["running"]
                for s in self.scans.values()
            )
            self.radio.set_scan_include_all(a, need)

    def start(
        self, adapters: set[str], auto: bool = False, *, scope: str = "audio"
    ) -> str:
        require(adapters, "busy", 409)
        sid = str(uuid4())
        self.scans[sid] = {
            "running": set(adapters),
            "auto": auto,
            "scope": scope,
            "end": self.clock() + (10 if auto else 30),
            "ids": {},
            "failed": False,
        }
        include_all = scope == "devices"
        for a in adapters:
            if a.startswith("pw-"):
                if scope == "audio":
                    self.observe(
                        a, {"sink": True, "name": self.adapters[a]["name"]}, only=sid
                    )
                self.scans[sid]["running"].discard(a)
            elif a not in self.tasks:
                task = asyncio.create_task(self.run(a, include_all=include_all))
                self.tasks[a] = task
                task.add_done_callback(partial(self.done, a))
            else:
                self._sync_include_all(a)
        return sid

    def done(self, a: str, t: asyncio.Task) -> None:
        if self.tasks.get(a) is t:
            self.tasks.pop(a)
            for s in self.scans.values():
                s["running"].discard(a)

    def result(self, sid: str) -> dict:
        s = self.scans.get(sid)
        if not s:
            raise Fault("not_found", 404)
        return {
            "scan_id": sid,
            "status": "running"
            if s["running"]
            else "failed"
            if s["failed"]
            else "completed",
            "candidates": [
                self.public(c)
                for c in self.found.values()
                if c["data"]["scan_id"] == sid and c["expires"] > self.clock()
            ],
        }

    def cancel(self, sid: str) -> None:
        if not self.scans.pop(sid, None):
            raise Fault("not_found", 404)
        for cid, c in list(self.found.items()):
            if c["data"]["scan_id"] == sid:
                self.expire(cid)
        self.idle()

    def idle(self) -> None:
        for a, t in self.tasks.items():
            if not t.cancelling() and not any(
                a in s["running"] for s in self.scans.values()
            ):
                t.cancel()
            else:
                self._sync_include_all(a)

    def pause(self, a: str) -> None:
        for s in self.scans.values():
            s["running"].discard(a)
        self.idle()

    def tick(self, busy: set[str], enabled: bool, subscribed: bool) -> None:
        now = self.clock()
        for sid, s in list(self.scans.items()):
            if s["auto"] and not enabled:
                self.cancel(sid)
            elif now >= s["end"] + 600:
                self.cancel(sid)
            elif now >= s["end"] or (s["auto"] and not subscribed):
                s["running"].clear()
        for cid, c in list(self.found.items()):
            if now >= c["expires"] or c["data"]["adapter_id"] not in self.available():
                self.expire(cid)
        for a in set(self.tasks) - self.available() | busy:
            self.pause(a)
        self.idle()

    async def close(self) -> None:
        for sid in list(self.scans):
            self.cancel(sid)
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
