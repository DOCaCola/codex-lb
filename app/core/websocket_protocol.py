"""Uvicorn WebSocket protocol whose keepalive treats inbound data as liveness.

Uvicorn's sans-I/O WebSocket protocol pings the client every
``ws_ping_interval`` seconds and fails the connection with 1011 when the
matching pong is not back within ``ws_ping_timeout`` seconds, even while the
client is still streaming frame bytes to us. Clients that write and read in a
single loop (the Codex Responses websocket pump) cannot answer a ping until
their current message is fully written, so a large ``response.create``
uploaded over a slow link (a full-history resend of ~100 MB at ~2 MB/s) was
cut off after exactly ``ping_interval + ping_timeout`` seconds, on every
reconnect attempt.

A peer that is delivering bytes is demonstrably alive. Here, receiving any
data while a ping is outstanding satisfies that ping: the pong deadline is
cancelled and the next ping is scheduled. A peer that sends nothing at all is
still closed after ``ws_ping_timeout``. This matches how codex-lb judges the
upstream side (``app.core.clients.codex.UpstreamWebSocketLiveness``).

The protocol also states the largest message it accepts in the connection
scope, so a handler can announce that limit in its handshake response the way
the Codex backend does.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from uvicorn.protocols.websockets.websockets_sansio_impl import WebSocketsSansIOProtocol
from websockets.http11 import Request

from app.core.clients.upstream_websocket_limits import MAX_MESSAGE_BYTES_HEADER

_SCOPE_EXTENSION = "codex_lb.websocket"


class InboundLivenessWebSocketProtocol(WebSocketsSansIOProtocol):
    def handle_connect(self, event: Request) -> None:
        super().handle_connect(event)
        if self.response.status_code == 101:
            # The application reads the scope once its task first runs.
            self.scope["extensions"][_SCOPE_EXTENSION] = {"max_message_bytes": self.config.ws_max_size}

    def data_received(self, data: bytes) -> None:
        super().data_received(data)
        if self.pong_timer is None:
            return
        self.pong_timer.cancel()
        self.pong_timer = None
        self.pending_ping_payload = None
        self.schedule_ping()


def max_message_bytes_accept_headers(scope: Mapping[str, Any]) -> list[tuple[bytes, bytes]]:
    """Handshake response header announcing the largest message this server accepts.

    The Codex client reads it and sends a larger request over HTTP without
    uploading it to a socket that would close with 1009. Empty under a server
    that does not state its limit; ASGI makes the scope's extensions optional.
    """
    extension = scope.get("extensions", {}).get(_SCOPE_EXTENSION)
    if extension is None:
        return []
    return [(MAX_MESSAGE_BYTES_HEADER.encode("ascii"), str(extension["max_message_bytes"]).encode("ascii"))]
