"""Advertise the HTTPS listener on explicitly enabled IPv4 LAN addresses."""

import asyncio
import logging
from ipaddress import IPv4Address

import ifaddr
from zeroconf import IPVersion, ServiceInfo
from zeroconf.asyncio import AsyncZeroconf

KIND = "_bluadio._tcp.local."
log = logging.getLogger(__name__)


def addresses(host: str) -> list[str]:
    result = set()
    for adapter in ifaddr.get_adapters():
        for item in adapter.ips:
            if not isinstance(item.ip, str) or host not in ("0.0.0.0", item.ip):
                continue
            ip = IPv4Address(item.ip)
            if not ip.is_loopback and not ip.is_unspecified and not ip.is_multicast:
                result.add(str(ip))
    return sorted(result)


def record(bridge: str, port: int, ips: list[str]) -> ServiceInfo:
    return ServiceInfo(
        KIND,
        f"Bluadio-{bridge}.{KIND}",
        port=port,
        parsed_addresses=ips,
        server=f"bluadio-{bridge}.local.",
        properties={"bridge_id": bridge, "api_major": "1"},
    )


async def advertise(host: str, port: int, bridge: str, stop: asyncio.Event) -> None:
    if host == "127.0.0.1":
        return
    while not stop.is_set():
        try:
            ips = await asyncio.to_thread(addresses, host)
            if ips:
                async with AsyncZeroconf(
                    interfaces=ips, ip_version=IPVersion.V4Only
                ) as mdns:
                    info = record(bridge, port, ips)
                    await mdns.async_register_service(info)
                    try:
                        while not stop.is_set():
                            try:
                                await asyncio.wait_for(stop.wait(), 15)
                                break
                            except TimeoutError:
                                pass
                            if ips != await asyncio.to_thread(addresses, host):
                                break
                    finally:
                        await mdns.async_unregister_service(info)
                continue
        except Exception:
            log.warning(
                "mDNS unavailable. Use the HTTPS address or check multicast access."
            )
        try:
            await asyncio.wait_for(stop.wait(), 15)
        except TimeoutError:
            pass
