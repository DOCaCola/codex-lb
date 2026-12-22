from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, cast

import aiohttp
import pytest
from aiohttp import web

from app.core.clock import REAL_CLOCK, REAL_SCHEDULER
from app.db.models import ModelSource
from app.modules.antigravity import transport
from app.modules.antigravity.inference import AntigravityAttempt
from app.modules.model_sources import forwarding

pytestmark = pytest.mark.unit


@pytest.fixture
async def cloud_code(
    unused_tcp_port, monkeypatch
) -> AsyncIterator[tuple[transport._Upstream, list[Any], asyncio.Event]]:
    """Cloud Code sends the finish reason, then ends the body once the event is set."""
    connections: list[Any] = []
    end = asyncio.Event()

    async def stream(request: web.Request) -> web.StreamResponse:
        connections.append(request.transport)
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(b'data: {"response":{}}\n\n')
        await end.wait()
        return response

    app = web.Application()
    app.router.add_post("/{path:.*}", stream)
    runner = web.AppRunner(app, shutdown_timeout=0.1)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", unused_tcp_port).start()
    session = aiohttp.ClientSession()

    @contextlib.asynccontextmanager
    async def lease() -> AsyncIterator[aiohttp.ClientSession]:
        yield session

    monkeypatch.setattr(forwarding, "lease_model_source_session", lease)
    source = ModelSource(
        id="src-1", name="Antigravity", kind="antigravity", base_url=f"http://127.0.0.1:{unused_tcp_port}"
    )
    prepared = SimpleNamespace(source=source, envelope={}, headers={}, access_token="token")
    attempt = cast(AntigravityAttempt, SimpleNamespace(prepared=prepared))
    try:
        yield transport._Upstream(attempt, scheduler=REAL_SCHEDULER, clock=REAL_CLOCK), connections, end
    finally:
        end.set()
        await session.close()
        await runner.cleanup()


@pytest.mark.asyncio
async def test_finished_stream_returns_its_connection_to_the_pool(cloud_code) -> None:
    upstream, connections, end = cloud_code
    for _ in range(2):
        end.clear()
        events = await upstream.open()
        await anext(events)
        asyncio.get_running_loop().call_later(0.05, end.set)
        await upstream.finish(events)
    assert len(connections) == 2
    assert connections[0] is connections[1]


@pytest.mark.asyncio
async def test_stream_that_stays_open_is_closed_after_a_bounded_wait(cloud_code, monkeypatch) -> None:
    upstream, connections, _ = cloud_code
    monkeypatch.setattr(transport, "STREAM_END_SECONDS", 0.05)
    for _ in range(2):
        events = await upstream.open()
        await anext(events)
        async with asyncio.timeout(1):
            await upstream.finish(events)
    assert connections[0] is not connections[1]
