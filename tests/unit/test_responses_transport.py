from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

import app.core.clients.proxy as http_client
import app.core.clients.proxy_websocket as ws_client
from app.core.clients.proxy_websocket import UpstreamWebSocket, UpstreamWebSocketMessage
from app.core.clients.responses_transport import ResponsesTransport
from app.core.clients.upstream_websocket_limits import upstream_websocket_message_limits
from app.core.config.settings import Settings
from app.core.upstream_proxy import ResolvedProxyEndpoint, ResolvedUpstreamRoute
from app.core.utils.sse import format_sse_event


async def receive_json(transport: UpstreamWebSocket):
    message = await transport.receive()
    assert message.kind == "text"
    assert message.text is not None
    return json.loads(message.text)


class Socket:
    def __init__(self, max_message_bytes=None):
        self.sent = []
        self.events = asyncio.Queue()
        self.closed = False
        self.max_message_bytes = max_message_bytes

    async def send_text(self, text):
        self.sent.append(text)

    async def send_bytes(self, data):
        self.sent.append(data)

    async def receive(self):
        return await self.events.get()

    def response_header(self, name):
        if name == "x-codex-websocket-max-message-bytes":
            return self.max_message_bytes
        return "turn-state" if name == "x-codex-turn-state" else None

    async def close(self, code=1000, reason=""):
        self.closed = True


@pytest.mark.asyncio
@pytest.mark.parametrize("routed", [False, True])
async def test_oversized_turn_uses_same_account_http_and_next_small_turn_uses_ws(monkeypatch, routed):
    socket = Socket()
    connect = AsyncMock(return_value=socket)
    settings = Settings()
    monkeypatch.setattr(http_client, "UPSTREAM_RESPONSE_CREATE_MAX_BYTES", 1024)
    monkeypatch.setattr(ws_client, "get_settings", lambda: settings)
    monkeypatch.setattr(ws_client, "_connect_upstream_websocket", connect)
    calls = []
    route = (
        ResolvedUpstreamRoute("required", "pool", ResolvedProxyEndpoint("endpoint", "https", "proxy.test", 443), None)
        if routed
        else None
    )

    async def stream(payload, headers, access_token, account_id, **kwargs):
        calls.append((payload.to_payload(), headers, access_token, account_id, kwargs))
        yield format_sse_event({"type": "response.created", "response": {"id": "resp_http"}})
        yield format_sse_event({"type": "response.completed", "response": {"id": "resp_http", "output": []}})

    monkeypatch.setattr(http_client, "stream_responses", stream)
    # The limit another account recorded decides before this one has its own.
    await upstream_websocket_message_limits.record_handshake("acct_other", 1024)
    image = {"type": "input_image", "image_url": "data:image/png;base64," + "A" * 2048}
    frame = {
        "type": "response.create",
        "model": "gpt-6-astra",
        "instructions": "",
        "input": [
            {"role": "user", "content": [image]},
            {"role": "user", "content": [{"type": "input_text", "text": "next"}]},
        ],
        "previous_response_id": "resp_previous",
        "store": False,
    }
    text = json.dumps(frame)
    transport = await ws_client.connect_responses_websocket(
        {"session_id": "session"},
        "account-token",
        "account-id",
        initial_request_text=text,
        allow_direct_egress=not routed,
        route=route,
        codex_lb_account_id=None,
    )
    try:
        connect.assert_not_awaited()
        await transport.send_text(text)
        assert (await receive_json(transport))["type"] == "response.created"
        assert (await receive_json(transport))["type"] == "response.completed"
        connect.assert_not_awaited()
        assert len(calls) == 1
        body, headers, token, account, kwargs = calls[0]
        assert body["input"] == frame["input"]
        assert body["previous_response_id"] == "resp_previous"
        assert body["store"] is False
        assert body["stream"] is True
        assert "type" not in body
        assert (headers, token, account) == ({"session_id": "session"}, "account-token", "account-id")
        assert kwargs["upstream_stream_transport_override"] == "http"
        assert kwargs["route"] is route
        assert kwargs["allow_direct_egress"] == (not routed)
        small = '{"type":"response.create","model":"gpt-6-astra","previous_response_id":"resp_http","input":[]}'
        await transport.send_text(small)
        connect.assert_awaited_once()
        assert socket.sent == [small]
        assert transport.response_header("x-codex-turn-state") == "turn-state"
    finally:
        await transport.close()
    assert socket.closed


def _create_frame(input_bytes: int) -> str:
    return json.dumps(
        {
            "type": "response.create",
            "model": "gpt-6-astra",
            "instructions": "",
            "input": [{"role": "user", "content": [{"type": "input_text", "text": "A" * input_bytes}]}],
            "store": False,
        }
    )


@pytest.mark.asyncio
async def test_announced_message_limit_replaces_the_default_budget(monkeypatch):
    socket = Socket(max_message_bytes="4096")
    connect = AsyncMock(return_value=socket)
    settings = Settings()
    monkeypatch.setattr(http_client, "UPSTREAM_RESPONSE_CREATE_MAX_BYTES", 1024)
    monkeypatch.setattr(ws_client, "get_settings", lambda: settings)
    monkeypatch.setattr(ws_client, "_connect_upstream_websocket", connect)
    http_bodies = []

    async def stream(payload, headers, access_token, account_id, **kwargs):
        http_bodies.append(payload.to_payload())
        yield format_sse_event({"type": "response.created", "response": {"id": "resp_http"}})
        yield format_sse_event({"type": "response.completed", "response": {"id": "resp_http", "output": []}})

    monkeypatch.setattr(http_client, "stream_responses", stream)
    small, between, over = _create_frame(16), _create_frame(2048), _create_frame(8192)
    exact = _create_frame(4096 - len(_create_frame(0)))
    assert len(exact) == 4096
    transport = await ws_client.connect_responses_websocket(
        {"session_id": "session"},
        "account-token",
        "account-id",
        initial_request_text=small,
        allow_direct_egress=True,
        codex_lb_account_id="acct_limit",
    )
    try:
        connect.assert_awaited_once()
        assert upstream_websocket_message_limits.announced_bytes("acct_limit") == 4096
        await transport.send_text(small)
        # Larger than the default budget, within what the handshake announced.
        await transport.send_text(between)
        await transport.send_text(exact)
        assert socket.sent == [small, between, exact]
        assert http_bodies == []
        await transport.send_text(over)
        assert (await receive_json(transport))["type"] == "response.created"
        assert (await receive_json(transport))["type"] == "response.completed"
        assert socket.sent == [small, between, exact]
        assert len(http_bodies) == 1
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_initial_turn_within_the_announced_limit_opens_the_websocket(monkeypatch):
    socket = Socket(max_message_bytes="4096")
    connect = AsyncMock(return_value=socket)
    settings = Settings()
    monkeypatch.setattr(http_client, "UPSTREAM_RESPONSE_CREATE_MAX_BYTES", 1024)
    monkeypatch.setattr(ws_client, "get_settings", lambda: settings)
    monkeypatch.setattr(ws_client, "_connect_upstream_websocket", connect)
    await upstream_websocket_message_limits.record_handshake("acct_limit", 4096)
    frame = _create_frame(2048)

    transport = await ws_client.connect_responses_websocket(
        {"session_id": "session"},
        "account-token",
        "account-id",
        initial_request_text=frame,
        allow_direct_egress=True,
        codex_lb_account_id="acct_limit",
    )
    try:
        connect.assert_awaited_once()
        await transport.send_text(frame)
        assert socket.sent == [frame]
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_handshake_without_a_limit_returns_the_account_to_the_default_budget(monkeypatch):
    socket = Socket()
    connect = AsyncMock(return_value=socket)
    settings = Settings()
    monkeypatch.setattr(http_client, "UPSTREAM_RESPONSE_CREATE_MAX_BYTES", 1024)
    monkeypatch.setattr(ws_client, "get_settings", lambda: settings)
    monkeypatch.setattr(ws_client, "_connect_upstream_websocket", connect)
    http_bodies = []

    async def stream(payload, headers, access_token, account_id, **kwargs):
        http_bodies.append(payload.to_payload())
        yield format_sse_event({"type": "response.created", "response": {"id": "resp_http"}})
        yield format_sse_event({"type": "response.completed", "response": {"id": "resp_http", "output": []}})

    monkeypatch.setattr(http_client, "stream_responses", stream)
    await upstream_websocket_message_limits.record_handshake("acct_limit", 4096)
    small, between = _create_frame(16), _create_frame(2048)

    transport = await ws_client.connect_responses_websocket(
        {"session_id": "session"},
        "account-token",
        "account-id",
        initial_request_text=small,
        allow_direct_egress=True,
        codex_lb_account_id="acct_limit",
    )
    try:
        assert upstream_websocket_message_limits.announced_bytes("acct_limit") is None
        await transport.send_text(between)
        assert (await receive_json(transport))["type"] == "response.created"
        assert (await receive_json(transport))["type"] == "response.completed"
        assert socket.sent == []
        assert len(http_bodies) == 1
    finally:
        await transport.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("announced", [None, "4096"])
async def test_first_turn_with_no_recorded_limit_dials_and_follows_the_handshake(monkeypatch, announced):
    socket = Socket(max_message_bytes=announced)
    connect = AsyncMock(return_value=socket)
    settings = Settings()
    monkeypatch.setattr(http_client, "UPSTREAM_RESPONSE_CREATE_MAX_BYTES", 1024)
    monkeypatch.setattr(ws_client, "get_settings", lambda: settings)
    monkeypatch.setattr(ws_client, "_connect_upstream_websocket", connect)
    http_bodies = []

    async def stream(payload, headers, access_token, account_id, **kwargs):
        http_bodies.append(payload.to_payload())
        yield format_sse_event({"type": "response.created", "response": {"id": "resp_http"}})
        yield format_sse_event({"type": "response.completed", "response": {"id": "resp_http", "output": []}})

    monkeypatch.setattr(http_client, "stream_responses", stream)
    # Larger than the default budget, and no account has recorded a limit.
    between = _create_frame(2048)

    transport = await ws_client.connect_responses_websocket(
        {"session_id": "session"},
        "account-token",
        "account-id",
        initial_request_text=between,
        allow_direct_egress=True,
        codex_lb_account_id="acct_limit",
    )
    try:
        connect.assert_awaited_once()
        await transport.send_text(between)
        if announced is None:
            assert (await receive_json(transport))["type"] == "response.created"
            assert (await receive_json(transport))["type"] == "response.completed"
            assert socket.sent == []
            assert len(http_bodies) == 1
        else:
            assert socket.sent == [between]
            assert http_bodies == []
        assert upstream_websocket_message_limits.announced_bytes("acct_limit") == (
            None if announced is None else int(announced)
        )
        connect.assert_awaited_once()
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_account_without_a_limit_dials_under_the_one_another_account_recorded(monkeypatch):
    socket = Socket(max_message_bytes="1500")
    connect = AsyncMock(return_value=socket)
    settings = Settings()
    monkeypatch.setattr(http_client, "UPSTREAM_RESPONSE_CREATE_MAX_BYTES", 1024)
    monkeypatch.setattr(ws_client, "get_settings", lambda: settings)
    monkeypatch.setattr(ws_client, "_connect_upstream_websocket", connect)
    http_bodies = []

    async def stream(payload, headers, access_token, account_id, **kwargs):
        http_bodies.append(payload.to_payload())
        yield format_sse_event({"type": "response.created", "response": {"id": "resp_http"}})
        yield format_sse_event({"type": "response.completed", "response": {"id": "resp_http", "output": []}})

    monkeypatch.setattr(http_client, "stream_responses", stream)
    await upstream_websocket_message_limits.record_handshake("acct_other", 4096)
    between, over = _create_frame(2048), _create_frame(8192)

    async def open_for(frame):
        return await ws_client.connect_responses_websocket(
            {"session_id": "session"},
            "account-token",
            "account-id",
            initial_request_text=frame,
            allow_direct_egress=True,
            codex_lb_account_id="acct_limit",
        )

    undialed = await open_for(over)
    try:
        connect.assert_not_awaited()
    finally:
        await undialed.close()

    transport = await open_for(between)
    try:
        connect.assert_awaited_once()
        # The account's own handshake announced less, and replaces the
        # borrowed limit for this account alone.
        assert upstream_websocket_message_limits.response_create_max_bytes("acct_limit") == 1500
        assert upstream_websocket_message_limits.announced_bytes("acct_other") == 4096
        await transport.send_text(between)
        assert (await receive_json(transport))["type"] == "response.created"
        assert (await receive_json(transport))["type"] == "response.completed"
        assert socket.sent == []
        assert len(http_bodies) == 1
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_undialed_connection_without_a_known_limit_dials_for_the_next_frame():
    socket = Socket()
    connect = AsyncMock(return_value=socket)

    async def stream(text):
        yield format_sse_event({"type": "response.completed", "response": {"id": "resp_http", "output": []}})

    transport = ResponsesTransport(
        None,
        connect=connect,
        stream_http=stream,
        predial_max_frame_bytes=lambda: None,
        socket_max_frame_bytes=lambda _: 1024,
    )
    try:
        assert transport.max_frame_bytes() is None
        await transport.send_text(_create_frame(2048))
        connect.assert_awaited_once()
        assert transport.max_frame_bytes() == 1024
        assert (await receive_json(transport))["type"] == "response.completed"
        assert socket.sent == []
    finally:
        await transport.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("announced", [None, "1500"])
async def test_lazy_handshake_decides_the_route_of_the_frame_that_dialed_it(monkeypatch, announced):
    socket = Socket(max_message_bytes=announced)
    connect = AsyncMock(return_value=socket)
    settings = Settings()
    monkeypatch.setattr(http_client, "UPSTREAM_RESPONSE_CREATE_MAX_BYTES", 1024)
    monkeypatch.setattr(ws_client, "get_settings", lambda: settings)
    monkeypatch.setattr(ws_client, "_connect_upstream_websocket", connect)
    http_bodies = []

    async def stream(payload, headers, access_token, account_id, **kwargs):
        http_bodies.append(payload.to_payload())
        yield format_sse_event({"type": "response.created", "response": {"id": "resp_http"}})
        yield format_sse_event({"type": "response.completed", "response": {"id": "resp_http", "output": []}})

    monkeypatch.setattr(http_client, "stream_responses", stream)
    # A limit retained from an earlier socket of the account.
    await upstream_websocket_message_limits.record_handshake("acct_limit", 4096)
    small, between, over = _create_frame(16), _create_frame(2048), _create_frame(8192)

    transport = await ws_client.connect_responses_websocket(
        {"session_id": "session"},
        "account-token",
        "account-id",
        initial_request_text=over,
        allow_direct_egress=True,
        codex_lb_account_id="acct_limit",
    )
    try:
        connect.assert_not_awaited()
        # Within the retained limit, so the socket is dialed. Its handshake
        # announces a lower limit, and the frame takes HTTP.
        await transport.send_text(between)
        connect.assert_awaited_once()
        assert (await receive_json(transport))["type"] == "response.created"
        assert (await receive_json(transport))["type"] == "response.completed"
        assert socket.sent == []
        assert len(http_bodies) == 1
        assert upstream_websocket_message_limits.announced_bytes("acct_limit") == (
            None if announced is None else int(announced)
        )
        await transport.send_text(small)
        assert socket.sent == [small]
        connect.assert_awaited_once()
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_connected_socket_keeps_the_limit_its_own_handshake_announced(monkeypatch):
    socket = Socket(max_message_bytes="4096")
    connect = AsyncMock(return_value=socket)
    settings = Settings()
    monkeypatch.setattr(http_client, "UPSTREAM_RESPONSE_CREATE_MAX_BYTES", 1024)
    monkeypatch.setattr(ws_client, "get_settings", lambda: settings)
    monkeypatch.setattr(ws_client, "_connect_upstream_websocket", connect)
    http_bodies = []

    async def stream(payload, headers, access_token, account_id, **kwargs):
        http_bodies.append(payload.to_payload())
        yield format_sse_event({"type": "response.created", "response": {"id": "resp_http"}})
        yield format_sse_event({"type": "response.completed", "response": {"id": "resp_http", "output": []}})

    monkeypatch.setattr(http_client, "stream_responses", stream)
    small, between, over = _create_frame(16), _create_frame(2048), _create_frame(8192)

    transport = await ws_client.connect_responses_websocket(
        {"session_id": "session"},
        "account-token",
        "account-id",
        initial_request_text=small,
        allow_direct_egress=True,
        codex_lb_account_id="acct_limit",
    )
    try:
        # Another socket of the account opens without a limit.
        await upstream_websocket_message_limits.record_handshake("acct_limit", None)
        await transport.send_text(between)
        assert socket.sent == [between]
        # Another socket of the account opens with a higher limit.
        await upstream_websocket_message_limits.record_handshake("acct_limit", 1 << 20)
        await transport.send_text(over)
        assert (await receive_json(transport))["type"] == "response.created"
        assert (await receive_json(transport))["type"] == "response.completed"
        assert socket.sent == [between]
        assert len(http_bodies) == 1
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_account_keeps_the_announced_limit_of_a_socket_that_carries_less(monkeypatch):
    class WholeFrameSocket:
        def __init__(self):
            self.sent = []
            self.closed = False

        async def send_str(self, data):
            self.sent.append(data)

        async def close(self, *, code=1000, message=b""):
            self.closed = True

    raw = WholeFrameSocket()
    # The aiohttp client writes each message as one frame.
    socket = ws_client.CodexUpstreamWebSocket(
        raw, response_headers={"x-codex-websocket-max-message-bytes": "134217728"}
    )
    connect = AsyncMock(return_value=socket)
    settings = Settings()
    monkeypatch.setattr(http_client, "UPSTREAM_RESPONSE_CREATE_MAX_BYTES", 1024)
    monkeypatch.setattr(ws_client, "get_settings", lambda: settings)
    monkeypatch.setattr(ws_client, "_connect_upstream_websocket", connect)
    http_bodies = []

    async def stream(payload, headers, access_token, account_id, **kwargs):
        http_bodies.append(payload.to_payload())
        yield format_sse_event({"type": "response.created", "response": {"id": "resp_http"}})
        yield format_sse_event({"type": "response.completed", "response": {"id": "resp_http", "output": []}})

    monkeypatch.setattr(http_client, "stream_responses", stream)
    small, between = _create_frame(16), _create_frame(2048)

    transport = await ws_client.connect_responses_websocket(
        {"session_id": "session"},
        "account-token",
        "account-id",
        initial_request_text=small,
        allow_direct_egress=True,
        codex_lb_account_id="acct_limit",
    )
    try:
        # The account keeps what the upstream announced, for sockets of any
        # client. This socket carries the whole-frame budget.
        assert upstream_websocket_message_limits.announced_bytes("acct_limit") == 134217728
        assert transport.max_frame_bytes() == 1024
        await transport.send_text(small)
        await transport.send_text(between)
        assert (await receive_json(transport))["type"] == "response.created"
        assert (await receive_json(transport))["type"] == "response.completed"
        assert raw.sent == [small]
        assert len(http_bodies) == 1
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_anchor_check_follows_the_limit_of_the_connected_socket(monkeypatch):
    import app.modules.proxy.service as proxy_service

    async def stream(text):
        yield ""

    requires_http = proxy_service._response_create_frame_requires_http
    between, over = _create_frame(2048), _create_frame(8192)
    connected = ResponsesTransport(
        Socket(),
        connect=AsyncMock(),
        stream_http=stream,
        predial_max_frame_bytes=lambda: 1 << 20,
        socket_max_frame_bytes=lambda _: 4096,
    )
    undialed = ResponsesTransport(
        None,
        connect=AsyncMock(),
        stream_http=stream,
        predial_max_frame_bytes=lambda: 1 << 20,
        socket_max_frame_bytes=lambda _: 4096,
    )
    try:
        # No limit is recorded, so a socket is dialed whatever the size.
        assert not requires_http(over, "acct_limit")

        # Another socket of the account announced a higher limit since.
        await upstream_websocket_message_limits.record_handshake("acct_limit", 1 << 20)

        assert not requires_http(between, "acct_limit", connected)
        assert requires_http(over, "acct_limit", connected)
        assert not requires_http(over, "acct_limit", undialed)
        # Before a connection exists, the account's limit decides.
        assert not requires_http(over, "acct_limit")
        # An account without one follows the limit another account recorded.
        assert not requires_http(over, "acct_other")
        await upstream_websocket_message_limits.record_handshake("acct_limit", 4096)
        assert not requires_http(between, "acct_other")
        assert requires_http(over, "acct_other")
    finally:
        await connected.close()
        await undialed.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("send", ["send_text", "send_bytes"])
async def test_lazily_dialed_socket_is_read_while_its_first_send_is_in_progress(send):
    release = asyncio.Event()

    class SlowSocket(Socket):
        async def send_text(self, text):
            await release.wait()
            await super().send_text(text)

        async def send_bytes(self, data):
            await release.wait()
            await super().send_bytes(data)

    socket = SlowSocket()

    async def stream(text):
        yield ""

    transport = ResponsesTransport(
        None,
        connect=AsyncMock(return_value=socket),
        stream_http=stream,
        predial_max_frame_bytes=lambda: 1024,
        socket_max_frame_bytes=lambda _: 1024,
    )
    try:
        receiving = asyncio.create_task(transport.receive())
        await asyncio.sleep(0)
        sending = asyncio.create_task(getattr(transport, send)("upload" if send == "send_text" else b"upload"))
        await socket.events.put(UpstreamWebSocketMessage(kind="closed", close_code=1009))
        # The peer's close reaches the owner although the send has not returned.
        closed = await asyncio.wait_for(receiving, timeout=1)
        assert (closed.kind, closed.close_code) == ("closed", 1009)
        assert not sending.done()
        release.set()
        await sending
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_utf8_boundary_and_interleaved_events_preserve_existing_ws_turn():
    socket = Socket()
    http_bodies = []
    release_http = asyncio.Event()

    async def stream(text):
        http_bodies.append(text)
        yield format_sse_event({"type": "response.created", "response": {"id": "http"}})
        await release_http.wait()
        yield format_sse_event({"type": "response.completed", "response": {"id": "http"}})

    transport = ResponsesTransport(
        socket,
        connect=AsyncMock(),
        stream_http=stream,
        predial_max_frame_bytes=lambda: 8,
        socket_max_frame_bytes=lambda _: 8,
    )
    try:
        await transport.send_text("é" * 4)
        assert socket.sent == ["é" * 4]
        await transport.send_text("é" * 4 + "x")
        assert (await receive_json(transport))["response"]["id"] == "http"
        await socket.events.put(
            UpstreamWebSocketMessage(kind="text", text='{"type":"response.completed","response":{"id":"ws"}}')
        )
        assert (await receive_json(transport))["response"]["id"] == "ws"
        release_http.set()
        assert (await receive_json(transport))["type"] == "response.completed"
        assert http_bodies == ["é" * 4 + "x"]
        assert not socket.closed
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_close_cancels_and_joins_backpressured_http_stream():
    finalized = asyncio.Event()
    started = asyncio.Event()
    emitted = []

    async def stream(text):
        try:
            started.set()
            for i in range(100):
                emitted.append(i)
                yield format_sse_event({"type": "response.output_text.delta", "delta": str(i)})
        finally:
            finalized.set()

    transport = ResponsesTransport(
        None,
        connect=AsyncMock(),
        stream_http=stream,
        predial_max_frame_bytes=lambda: 1,
        socket_max_frame_bytes=lambda _: 1,
    )
    await transport.send_text("large")
    await started.wait()
    assert len(emitted) <= 2
    await transport.close()
    assert finalized.is_set()
    assert (await transport.receive()).kind == "closed"


@pytest.mark.asyncio
async def test_ws_close_waits_for_http_terminal():
    socket = Socket()
    release = asyncio.Event()

    async def stream(text):
        yield format_sse_event({"type": "response.created", "response": {"id": "http"}})
        await release.wait()
        yield format_sse_event({"type": "response.completed", "response": {"id": "http"}})

    transport = ResponsesTransport(
        socket,
        connect=AsyncMock(),
        stream_http=stream,
        predial_max_frame_bytes=lambda: 1,
        socket_max_frame_bytes=lambda _: 1,
    )
    try:
        await transport.send_text("large")
        await transport.receive()
        await socket.events.put(UpstreamWebSocketMessage(kind="closed", close_code=1000))
        release.set()
        assert (await receive_json(transport))["type"] == "response.completed"
        assert (await transport.receive()).kind == "closed"
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_close_during_lazy_connect_disposes_unsent_socket():
    socket = Socket()
    connecting = asyncio.Event()
    release = asyncio.Event()

    async def connect():
        connecting.set()
        await release.wait()
        return socket

    async def stream(text):
        yield ""

    transport = ResponsesTransport(
        None,
        connect=connect,
        stream_http=stream,
        predial_max_frame_bytes=lambda: 1024,
        socket_max_frame_bytes=lambda _: 1024,
    )
    send = asyncio.create_task(transport.send_text("small"))
    await connecting.wait()
    await transport.close()
    release.set()
    with pytest.raises(RuntimeError, match="closed during websocket connect"):
        await send
    assert socket.closed
    assert socket.sent == []


@pytest.mark.asyncio
async def test_http_turn_admission_is_bounded_and_close_wakes_waiting_send():
    started = asyncio.Event()
    calls = []

    async def stream(text):
        calls.append(text)
        started.set()
        await asyncio.Event().wait()
        yield ""

    transport = ResponsesTransport(
        None,
        connect=AsyncMock(),
        stream_http=stream,
        predial_max_frame_bytes=lambda: 1,
        socket_max_frame_bytes=lambda _: 1,
    )
    await transport.send_text("first")
    await started.wait()
    waiting = asyncio.create_task(transport.send_text("second"))
    await asyncio.sleep(0)
    assert not waiting.done()
    assert calls == ["first"]
    await transport.close()
    with pytest.raises(RuntimeError, match="closed"):
        await waiting
    assert calls == ["first"]


@pytest.mark.asyncio
async def test_new_http_turn_cannot_dispatch_behind_pending_ws_close():
    socket = Socket()
    release = asyncio.Event()
    calls = []

    async def stream(text):
        calls.append(text)
        yield format_sse_event({"type": "response.created", "response": {"id": "http"}})
        await release.wait()
        yield format_sse_event({"type": "response.completed", "response": {"id": "http"}})

    transport = ResponsesTransport(
        socket,
        connect=AsyncMock(),
        stream_http=stream,
        predial_max_frame_bytes=lambda: 1,
        socket_max_frame_bytes=lambda _: 1,
    )
    try:
        await transport.send_text("first")
        await transport.receive()
        await socket.events.put(UpstreamWebSocketMessage(kind="closed", close_code=1000))
        await asyncio.sleep(0)
        waiting = asyncio.create_task(transport.send_text("second"))
        release.set()
        assert (await receive_json(transport))["type"] == "response.completed"
        with pytest.raises(RuntimeError, match="websocket has closed"):
            await waiting
        assert calls == ["first"]
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_interrupt_http_ends_turn_incomplete_with_completed_items():
    finalized = asyncio.Event()
    calls = []
    item = {"type": "message", "id": "msg_1", "role": "assistant", "content": []}

    async def stream(text):
        calls.append(text)
        try:
            yield format_sse_event({"type": "response.created", "response": {"id": "resp_http"}})
            yield format_sse_event({"type": "response.output_item.done", "output_index": 0, "item": item})
            await asyncio.Event().wait()
            yield ""
        finally:
            finalized.set()

    connect = AsyncMock()
    transport = ResponsesTransport(
        None, connect=connect, stream_http=stream, predial_max_frame_bytes=lambda: 1, socket_max_frame_bytes=lambda _: 1
    )
    try:
        await transport.send_text("large")
        assert (await receive_json(transport))["type"] == "response.created"
        assert (await receive_json(transport))["type"] == "response.output_item.done"

        assert await transport.interrupt_http("resp_http")

        assert finalized.is_set()
        assert await receive_json(transport) == {
            "type": "response.incomplete",
            "response": {
                "id": "resp_http",
                "object": "response",
                "status": "incomplete",
                "incomplete_details": {"reason": "interrupted"},
                "output": [item],
            },
        }
        connect.assert_not_awaited()
        await transport.send_text("next")
        assert (await receive_json(transport))["type"] == "response.created"
        assert calls == ["large", "next"]
    finally:
        await transport.close()


@pytest.mark.asyncio
async def test_interrupt_http_ignores_other_and_finished_responses():
    release = asyncio.Event()

    async def stream(text):
        yield format_sse_event({"type": "response.created", "response": {"id": "resp_http"}})
        await release.wait()
        yield format_sse_event({"type": "response.completed", "response": {"id": "resp_http", "output": []}})

    transport = ResponsesTransport(
        None,
        connect=AsyncMock(),
        stream_http=stream,
        predial_max_frame_bytes=lambda: 1,
        socket_max_frame_bytes=lambda _: 1,
    )
    try:
        await transport.send_text("large")
        assert (await receive_json(transport))["type"] == "response.created"

        assert not await transport.interrupt_http("resp_other")

        release.set()
        assert (await receive_json(transport))["type"] == "response.completed"
        assert not await transport.interrupt_http("resp_http")
        assert transport._events.empty()
    finally:
        await transport.close()
