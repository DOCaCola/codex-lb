"""The downstream websocket handshake announces the largest message the server accepts.

The Codex client reads ``x-codex-websocket-max-message-bytes`` from the
handshake response and sends a larger request over HTTP. Without it the client
uploads the whole request before the server closes the socket with 1009.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
import uvicorn
from uvicorn.protocols.websockets.websockets_sansio_impl import WebSocketsSansIOProtocol
from websockets.asyncio.client import connect

from app.cli import _load_websocket_protocol_class
from app.core.websocket_protocol import max_message_bytes_accept_headers

pytestmark = pytest.mark.integration

_WS_MAX_SIZE = 3 * 1024 * 1024


async def _announcing_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
    assert scope["type"] == "websocket"
    await receive()
    await send(
        {
            "type": "websocket.accept",
            "headers": [(b"x-codex-turn-state", b"turn"), *max_message_bytes_accept_headers(scope)],
        }
    )
    await receive()


@asynccontextmanager
async def _serve(ws_protocol: type[asyncio.Protocol]) -> AsyncIterator[int]:
    config = uvicorn.Config(
        app=_announcing_app,
        host="127.0.0.1",
        port=0,
        lifespan="off",
        ws=ws_protocol,
        ws_max_size=_WS_MAX_SIZE,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    serve_task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10.0):
            while not server.started:
                await asyncio.sleep(0.01)
        yield server.servers[0].sockets[0].getsockname()[1]
    finally:
        server.should_exit = True
        await serve_task


async def _handshake_headers(port: int) -> Any:
    async with connect(f"ws://127.0.0.1:{port}/") as connection:
        assert connection.response is not None
        return connection.response.headers


async def test_handshake_announces_the_server_message_limit() -> None:
    async with _serve(_load_websocket_protocol_class()) as port:
        headers = await _handshake_headers(port)

    assert headers.get_all("x-codex-websocket-max-message-bytes") == [str(_WS_MAX_SIZE)]
    assert headers["x-codex-turn-state"] == "turn"


async def test_server_that_states_no_limit_announces_none() -> None:
    async with _serve(WebSocketsSansIOProtocol) as port:
        headers = await _handshake_headers(port)

    assert headers.get_all("x-codex-websocket-max-message-bytes") == []
    assert headers["x-codex-turn-state"] == "turn"


def test_scope_without_extensions_announces_none() -> None:
    # ASGI makes the scope's extensions optional; in-process servers omit them.
    assert max_message_bytes_accept_headers({"type": "websocket"}) == []
