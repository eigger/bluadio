"""BlueZ system bus client. No default agent. Turns adapters on, never off."""

import asyncio
import hashlib
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from dbus_fast import BusType, Message, MessageType, Variant
from dbus_fast.aio import MessageBus

from .ledger import Fault, require

BLUEZ = "org.bluez"
DBUS = "org.freedesktop.DBus"
ADAPTER = BLUEZ + ".Adapter1"
DEVICE = BLUEZ + ".Device1"
SINK = "0000110b-0000-1000-8000-00805f9b34fb"
AGENT = "/org/bluadio/agent"
SEARCH = 12
LIMIT = 32  # For the search and Pair. Ending them must fit in the 55 s job.


NOTED = ("Paired", "Connected", "ServicesResolved")
STEPS = (
    "Pair",
    "CancelPairing",
    "ConnectProfile",
    "DisconnectProfile",
    "Disconnect",
    "RemoveDevice",
)


def ending(path: str) -> str:
    """The last two address parts, as Home Assistant shows them."""
    return path.rsplit("/dev_", 1)[-1][-5:].replace("_", ":")


def props(values: dict) -> dict:
    return {k: v.value for k, v in values.items()}


def transport(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    try:
        parts = (
            (Path("/sys/class/bluetooth") / name / "device").resolve(strict=True).parts
        )
    except OSError:
        return "unknown"
    if any(p.startswith("usb") for p in parts):
        return "usb"
    return "onboard" if "platform" in parts else "unknown"


async def settle(operation: asyncio.Task) -> None:
    try:
        await asyncio.shield(operation)
    except asyncio.CancelledError as exc:
        # A second cancellation cannot prove that the remote operation completed.
        operation.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        raise TimeoutError from exc


class BlueZ:
    def __init__(self) -> None:
        self.bus: MessageBus | None = None
        self.lock = asyncio.Lock()
        self.owner = ""
        self.agent = False
        self.allowed: dict[str, Callable[[], bool]] = {}
        self.paths: dict[str, str] = {}
        self.devices: dict[str, dict] = {}
        self.observers: dict[str, Callable[[dict], None]] = {}
        self.listed = False  # BlueZ has answered, even if it had no adapter.
        self.trace: Callable[[str, dict], None] | None = None
        self.repeated = ("", "")

    async def call(
        self,
        path: str,
        interface: str,
        member: str,
        sig: str = "",
        body: list | None = None,
        dest: str = BLUEZ,
        limit: float | None = None,
    ) -> list:
        if not self.bus or not self.bus.connected:
            raise Fault("adapter_unavailable")
        msg = Message(
            destination=self.owner if dest == BLUEZ and self.owner else dest,
            path=path,
            interface=interface,
            member=member,
            signature=sig,
            body=body or [],
        )
        async with asyncio.timeout(limit or (18 if member == "ConnectProfile" else 5)):
            reply = await self.bus.call(msg)
        if not reply:
            raise TimeoutError
        if reply.message_type != MessageType.METHOD_RETURN:
            if (
                member == "ConnectProfile"
                and reply.sender == self.owner
                and reply.error_name == "org.bluez.Error.AlreadyConnected"
            ):
                self.note(member, path, body, "")
                return []
            self.note(member, path, body, str(reply.error_name))
            if member in ("Pair", "ConnectProfile") and (
                reply.sender != self.owner
                or reply.error_name
                in ("org.freedesktop.DBus.Error.NoReply", "org.bluez.Error.InProgress")
            ):
                raise TimeoutError
            raise Fault("pairing_rejected" if member == "Pair" else "disconnected")
        self.note(member, path, body, "")
        return reply.body

    def tell(self, kind: str, **data: object) -> None:
        if self.trace:
            self.trace("bluetooth." + kind, data)

    def note(self, member: str, path: str, body: list | None, error: str) -> None:
        """The API joins many reasons in one code, so keep the original here."""
        if member == "RemoveDevice" and body:
            path = body[0]
        if member in STEPS:
            result = f"failed: {error}" if error else "done"
            print(f"Bluetooth {member} {ending(path)} {result}", flush=True)
            self.tell("call", method=member, device=ending(path), error=error or None)
        elif error or member in ("StartDiscovery", "StopDiscovery", "Set"):
            # A stopped BlueZ fails the same way every few seconds.
            if not error or (member, error) != self.repeated:
                self.tell("call", method=member, error=error or None)
            self.repeated = (member, error)

    async def open(self) -> None:
        async with self.lock:
            if not self.bus or not self.bus.connected:
                self.bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
                self.bus.add_message_handler(self.handle)
                self.owner = ""
                self.agent = False
                await self.call(
                    "/org/freedesktop/DBus",
                    DBUS,
                    "AddMatch",
                    "s",
                    ["type='signal',sender='org.bluez'"],
                    DBUS,
                )
            owner = (
                await self.call(
                    "/org/freedesktop/DBus", DBUS, "GetNameOwner", "s", [BLUEZ], DBUS
                )
            )[0]
            if owner != self.owner:
                self.agent = False
                self.allowed.clear()
                self.owner = owner

    def handle(self, message: Message) -> Message | None:
        if not self.owner or message.sender != self.owner:
            return None
        if (
            message.message_type == MessageType.METHOD_CALL
            and message.path == AGENT
            and message.interface == BLUEZ + ".Agent1"
        ):
            if message.member in ("Cancel", "Release"):
                if message.member == "Release":
                    self.agent = False
                return Message.new_method_return(message)
            if message.body:
                valid = self.allowed.get(message.body[0])
                if (
                    valid
                    and valid()
                    and (
                        message.member == "RequestAuthorization"
                        or (
                            message.member == "AuthorizeService"
                            and message.body[1:] == [SINK]
                        )
                    )
                ):
                    self.tell("request", method=message.member, allowed=True)
                    return Message.new_method_return(message)
            print(f"Bluetooth {message.member} refused", flush=True)
            self.tell("request", method=message.member, allowed=False)
            return Message.new_error(
                message,
                "org.bluez.Error.Rejected",
                "Only approved Just Works pairing is supported.",
            )
        if message.message_type != MessageType.SIGNAL:
            return None
        if message.member == "InterfacesAdded":
            path, interfaces = message.body
            if DEVICE in interfaces:
                self.update(path, props(interfaces[DEVICE]))
        elif (
            message.member == "PropertiesChanged"
            and message.body[0] == DEVICE
            and message.path
        ):
            self.update(message.path, props(message.body[1]))
        elif message.member == "InterfacesRemoved":
            path, removed = message.body
            if DEVICE in removed:
                self.devices.pop(path, None)
                self.tell("forgotten", device=ending(path))
        return None

    def update(self, path: str, delta: dict) -> None:
        d = self.devices.setdefault(path, {})
        d.update(delta)
        if noted := {k: delta[k] for k in NOTED if k in delta}:
            self.tell("device", device=ending(path), **noted)
        observe = self.observers.get(d.get("Adapter", ""))
        if (
            not observe
            or "RSSI" not in delta
            or not d.get("Address")
            or d.get("AddressType") == "random"
        ):
            return
        observe(
            {
                "address": d["Address"],
                "name": d.get("Name"),
                "sink": SINK in d.get("UUIDs", []),
                "audio": (d.get("Class", 0) & 0x1F00) == 0x400,
                "rssi": delta["RSSI"],
            }
        )

    async def objects(self) -> dict:
        return (
            await self.call(
                "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"
            )
        )[0]

    async def adapters(self) -> list[dict]:
        await self.open()
        objects = await self.objects()
        self.devices = {p: props(o[DEVICE]) for p, o in objects.items() if DEVICE in o}
        self.paths = {}
        self.listed = True
        result = []
        for path, o in objects.items():
            if ADAPTER not in o:
                continue
            d = props(o[ADAPTER])
            if not d.get("Address"):
                continue
            aid = "bt-" + hashlib.sha256(d["Address"].upper().encode()).hexdigest()[:24]
            self.paths[aid] = path
            classic = (
                "Roles" not in d
                or bool(d.get("Class"))
                or "central" not in d["Roles"]
                or any(u.startswith("000011") for u in d.get("UUIDs", []))
            )
            result.append(
                {
                    "adapter_id": aid,
                    "name": d.get("Name", "Bluetooth"),
                    "transport": transport(path),
                    "available": bool(d.get("Powered") and classic),
                    "capacity": 1,
                    "active_speaker_ids": [],
                    "error_code": "powered_off"
                    if not d.get("Powered")
                    else None
                    if classic
                    else "classic_unconfirmed",
                }
            )
        return result

    async def bonded(self) -> list[tuple[str, str, str, bool]]:
        """Paired speakers: adapter, address, name and whether one is connected."""
        await self.adapters()
        names = {path: adapter for adapter, path in self.paths.items()}
        return [
            (
                names[d["Adapter"]],
                d["Address"].upper(),
                d.get("Name", ""),
                bool(d.get("Connected")),
            )
            for d in self.devices.values()
            if d.get("Paired")
            and d.get("Address")
            and d.get("AddressType") != "random"
            and SINK in d.get("UUIDs", [])
            and d.get("Adapter") in names
        ]

    def linked(self, adapter: str, address: str) -> bool | None:
        """Whether BlueZ last reported this speaker connected. None before it did."""
        if not self.listed:
            return None
        path = self.paths.get(adapter)
        return path is not None and any(
            d.get("Adapter") == path and bool(d.get("Connected"))
            for d in self.devices.values()
            if d.get("Address", "").upper() == address.upper()
        )

    def verify(self, adapter: str, obj: dict) -> dict:
        """The path may belong to another adapter after one was unplugged."""
        d = props(obj.get(ADAPTER, {}))
        digest = hashlib.sha256(d.get("Address", "").upper().encode()).hexdigest()
        require(adapter == "bt-" + digest[:24], "adapter_unavailable", 409)
        return d

    async def power(self, adapter: str) -> None:
        """Turn on one adapter. BlueZ answers Busy while it is still starting."""
        path = self.paths[adapter]
        async with asyncio.timeout(5):
            while not self.verify(adapter, (await self.objects()).get(path, {})).get(
                "Powered"
            ):
                with suppress(Fault):
                    await self.call(
                        path,
                        "org.freedesktop.DBus.Properties",
                        "Set",
                        "ssv",
                        [ADAPTER, "Powered", Variant("b", True)],
                    )
                await asyncio.sleep(0.5)

    async def scan(self, adapter: str, observe: Callable[[dict], None]) -> None:
        path = self.paths[adapter]
        await self.call(
            path,
            ADAPTER,
            "SetDiscoveryFilter",
            "a{sv}",
            [{"Transport": Variant("s", "bredr")}],
        )
        self.observers[path] = observe
        try:
            await self.call(path, ADAPTER, "StartDiscovery")
            await asyncio.Event().wait()
        finally:
            self.observers.pop(path, None)
            await self.call(path, ADAPTER, "StopDiscovery")

    async def device(self, a: str, address: str) -> tuple[str, dict]:
        path = self.paths[a]
        objects = await self.objects()
        self.verify(a, objects.get(path, {}))
        for remote, obj in objects.items():
            if DEVICE in obj:
                d = props(obj[DEVICE])
                if d.get("Adapter") == path and d.get("Address", "").upper() == address:
                    return remote, d
        raise Fault("bond_missing")

    async def find(self, adapter: str, address: str) -> None:
        """Search until this speaker answers. Other devices are ignored."""
        seen = asyncio.Event()

        def observe(found: dict) -> None:
            if found["address"].upper() == address:
                seen.set()

        scan = asyncio.create_task(self.scan(adapter, observe))
        wait = asyncio.create_task(seen.wait())
        try:
            await asyncio.wait(
                (scan, wait), timeout=SEARCH, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            wait.cancel()
            scan.cancel()
            ended = scan.done()
            await asyncio.gather(scan, wait, return_exceptions=True)
        if ended:  # The search itself failed. Do not blame the speaker.
            raise Fault("adapter_unavailable")

    async def request(
        self, adapter: str, address: str, path: str, end: float, stop: asyncio.Event
    ) -> None:
        """Pair, or stop it when asked or at the limit and prove that BlueZ gave up.

        An unknown result would keep the adapter blocked until the next boot.
        """
        left = end - asyncio.get_running_loop().time()
        pair = asyncio.create_task(self.call(path, DEVICE, "Pair", limit=40))
        halt = asyncio.create_task(stop.wait())
        try:
            await asyncio.wait(
                (pair, halt), timeout=left, return_when=asyncio.FIRST_COMPLETED
            )
            if pair.done():
                await pair
                return
            with suppress(Fault, TimeoutError):
                await self.call(path, DEVICE, "CancelPairing", limit=1)
            await asyncio.wait((pair,), timeout=1)
            if pair.done():
                try:
                    await pair
                    return
                except Fault:
                    raise Fault("timeout") from None
            with suppress(Fault):
                await self.remove(adapter, address)
            try:
                await self.device(adapter, address)
            except Fault as exc:
                if exc.code == "bond_missing":
                    raise Fault("timeout") from None
                raise TimeoutError from exc
            raise TimeoutError
        finally:
            pair.cancel()
            halt.cancel()
            await asyncio.gather(pair, halt, return_exceptions=True)

    async def pair(self, adapter: str, address: str, valid: Callable[[], bool]) -> bool:
        clock = asyncio.get_running_loop().time
        end = clock() + LIMIT
        try:
            path, d = await self.device(adapter, address)
        except Fault as exc:
            if exc.code != "bond_missing":
                raise
            # BlueZ forgets an unpaired device about 30 seconds after a search ends.
            await self.find(adapter, address)
            path, d = await self.device(adapter, address)
        if d.get("Paired"):
            require(SINK in d.get("UUIDs", []), "unsupported_profile", 409)
            return False
        async with self.lock:
            if not self.agent:
                await self.call(
                    "/org/bluez",
                    BLUEZ + ".AgentManager1",
                    "RegisterAgent",
                    "os",
                    [AGENT, "NoInputNoOutput"],
                )
                self.agent = True
        require(valid(), "lease_expired", 409)
        self.allowed[path] = valid
        stop = asyncio.Event()

        async def start_pair() -> None:
            require(valid(), "lease_expired", 409)
            await self.request(adapter, address, path, end, stop)

        operation = asyncio.create_task(start_pair())
        try:
            try:
                await asyncio.shield(operation)
            except asyncio.CancelledError:
                self.allowed.pop(path, None)
                stop.set()
                try:
                    await settle(operation)
                except Fault:  # BlueZ ended it without a pairing.
                    raise asyncio.CancelledError from None
                await self.remove(adapter, address)
                raise
            try:
                _, d = await self.device(adapter, address)
                # Some speakers name their services only after pairing.
                late = clock() + 5
                while (
                    d.get("Paired")
                    and SINK not in d.get("UUIDs", [])
                    and not d.get("ServicesResolved")
                    and clock() < late
                ):
                    await asyncio.sleep(0.5)
                    _, d = await self.device(adapter, address)
                require(
                    d.get("Paired") and SINK in d.get("UUIDs", []),
                    "unsupported_profile",
                    409,
                )
                return True
            except BaseException:
                await self.remove(adapter, address)
                raise
        finally:
            self.allowed.pop(path, None)

    async def connect(
        self, adapter: str, address: str, valid: Callable[[], bool]
    ) -> None:
        path, d = await self.device(adapter, address)
        require(d.get("Paired"), "bond_missing", 409)
        require(SINK in d.get("UUIDs", []), "unsupported_profile", 409)
        require(valid(), "lease_expired", 409)

        async def start_connect() -> None:
            require(valid(), "lease_expired", 409)
            await self.call(path, DEVICE, "ConnectProfile", "s", [SINK])

        operation = asyncio.create_task(start_connect())
        try:
            await asyncio.shield(operation)
        except asyncio.CancelledError:
            # Cancellation of a Python waiter is not a BlueZ completion signal.
            await settle(operation)
            raise

    async def disconnect(self, adapter: str, address: str) -> bool:
        try:
            path, d = await self.device(adapter, address)
            if d.get("Connected"):
                try:
                    await self.call(path, DEVICE, "DisconnectProfile", "s", [SINK])
                except Fault as exc:
                    if exc.code == "adapter_unavailable":
                        raise
                path, d = await self.device(adapter, address)
            if d.get("Connected"):
                await self.call(path, DEVICE, "Disconnect")
                _, d = await self.device(adapter, address)
            return d.get("Connected") is False
        except Fault as exc:
            return exc.code == "bond_missing"

    async def remove(self, adapter: str, address: str) -> None:
        path, _ = await self.device(adapter, address)
        await self.call(self.paths[adapter], ADAPTER, "RemoveDevice", "o", [path])

    async def close(self) -> None:
        if self.bus:
            self.bus.disconnect()
