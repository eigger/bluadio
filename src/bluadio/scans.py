"""Shared BR/EDR discovery. The candidate list never exposes a remote address."""

import asyncio
import hmac
import math
import re
from collections.abc import Callable
from functools import partial
from uuid import uuid4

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
        if not obs.get("sink") and not obs.get("audio"):
            return
        wired = a.startswith("pw-")
        address = a if wired else obs["address"].upper()
        device = (
            hmac.digest(
                session.secret, f"{self.bridge_id}/{a}".encode(), "sha256"
            ).hex()
            if wired
            else device_key(session.secret, address)
        )
        for sid, s in self.scans.items():
            if (only is not None and sid != only) or a not in s["running"]:
                continue
            cid = s["ids"].setdefault((a, device), str(uuid4()))
            previous = self.found.get(cid, {}).get("data", {})
            data = {
                "scan_id": sid,
                "candidate_id": cid,
                "device_key": device,
                "adapter_id": a,
                "name": obs.get("name") or "Bluetooth",
                "address_suffix": address[-5:],
                "capability": "a2dp_sink" if obs.get("sink") else "unknown",
            }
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

    async def run(self, a: str) -> None:
        try:
            async with asyncio.timeout(30):
                await self.radio.scan(
                    a, lambda observation: self.observe(a, observation)
                )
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

    def start(self, adapters: set[str], auto: bool = False) -> str:
        require(adapters, "busy", 409)
        sid = str(uuid4())
        self.scans[sid] = {
            "running": set(adapters),
            "auto": auto,
            "end": self.clock() + (10 if auto else 30),
            "ids": {},
            "failed": False,
        }
        for a in adapters:
            if a.startswith("pw-"):
                self.observe(
                    a, {"sink": True, "name": self.adapters[a]["name"]}, only=sid
                )
                self.scans[sid]["running"].discard(a)
            elif a not in self.tasks:
                task = asyncio.create_task(self.run(a))
                self.tasks[a] = task
                task.add_done_callback(partial(self.done, a))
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
