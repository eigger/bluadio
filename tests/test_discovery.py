import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from bluadio import discovery


async def test_announcement(monkeypatch):
    stop = asyncio.Event()
    fake = AsyncMock()
    fake.async_register_service.side_effect = lambda info: stop.set()
    factory = AsyncMock()
    factory.__aenter__.return_value = fake
    monkeypatch.setattr(discovery, "AsyncZeroconf", lambda **kw: factory)
    ips = [
        SimpleNamespace(ip=v)
        for v in ("127.0.0.1", "192.0.2.1", "192.0.2.2", ("::1", 0, 0))
    ]
    monkeypatch.setattr(
        discovery.ifaddr, "get_adapters", lambda: [SimpleNamespace(ips=ips)]
    )
    bridge = str(uuid4())
    await discovery.advertise("127.0.0.1", 8787, bridge, stop)
    fake.async_register_service.assert_not_awaited()
    await asyncio.wait_for(discovery.advertise("192.0.2.1", 8787, bridge, stop), 2)
    info = fake.async_register_service.await_args.args[0]
    assert info.properties == {b"bridge_id": bridge.encode(), b"api_major": b"1"}
    assert info.parsed_addresses() == ["192.0.2.1"]
    assert info.port == 8787
    fake.async_unregister_service.assert_awaited_once_with(info)
