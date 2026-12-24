from __future__ import annotations

import asyncio
import gc
import json
from unittest.mock import AsyncMock, Mock

import anyio
import pytest
from starlette.responses import JSONResponse, StreamingResponse
from starlette.websockets import WebSocket

from app.db.models import ModelSource
from app.modules.model_sources import websocket as bridge
from app.modules.proxy import api
from app.modules.proxy.request_policy import resolve_model_without_redirect
from app.modules.proxy.service import ProxyService

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("hint,expected", [("12", "12"), ("garbage", None)])
async def test_error_preserves_only_valid_retry_header(monkeypatch, native, hint, expected):
    incoming, outgoing = asyncio.Queue(), asyncio.Queue()
    await incoming.put({"type": "websocket.connect"})
    websocket = WebSocket({"type": "websocket", "path": "/v1/responses", "headers": []}, incoming.get, outgoing.put)
    await websocket.accept()
    await outgoing.get()
    source = Mock(spec=ModelSource)
    monkeypatch.setattr(bridge, "select_responses_model_source", AsyncMock(return_value=(source, "test")))
    response = JSONResponse(
        {"error": {"code": "limited", "message": "wait"}},
        status_code=429,
        headers={"Retry-After": hint, "Set-Cookie": "private", "Authorization": "private"},
    )
    monkeypatch.setattr(api, "responses" if native else "v1_responses", AsyncMock(return_value=response))
    service = Mock(spec=ProxyService)
    service._refresh_websocket_api_key_policy = AsyncMock(return_value=None)
    await bridge.handle_source_frame(
        websocket,
        bridge.SourceWebSocketReceiver(websocket),
        {"type": "response.create", "model": "test", "input": "Hi"},
        service=service,
        api_key=None,
        send_lock=anyio.Lock(),
        native_turn_pending=False,
        native_codex=native,
        model_resolution=resolve_model_without_redirect("test", None),
        prohibit_fast_mode=False,
    )
    event = json.loads((await outgoing.get())["text"])
    assert event["status"] == 429 and event["error"]["code"] == "limited"
    assert event.get("headers", {}) == ({"retry-after": expected} if expected else {})


@pytest.mark.parametrize("native", [False, True])
async def test_native_source_turn_opens_with_the_pool_usage_event(monkeypatch, native):
    incoming, outgoing = asyncio.Queue(), asyncio.Queue()
    await incoming.put({"type": "websocket.connect"})
    websocket = WebSocket({"type": "websocket", "path": "/v1/responses", "headers": []}, incoming.get, outgoing.put)
    await websocket.accept()
    await outgoing.get()

    async def body():
        yield 'data: {"type":"response.completed","response":{"id":"resp_src","status":"completed"}}\n\n'

    response = StreamingResponse(
        body(),
        headers={"x-codex-primary-used-percent": "25.0", "x-codex-primary-window-minutes": "300"},
    )
    source = Mock(spec=ModelSource)
    monkeypatch.setattr(bridge, "select_responses_model_source", AsyncMock(return_value=(source, "test")))
    monkeypatch.setattr(api, "responses" if native else "v1_responses", AsyncMock(return_value=response))
    service = Mock(spec=ProxyService)
    service._refresh_websocket_api_key_policy = AsyncMock(return_value=None)
    await bridge.handle_source_frame(
        websocket,
        bridge.SourceWebSocketReceiver(websocket),
        {"type": "response.create", "model": "test", "input": "Hi"},
        service=service,
        api_key=None,
        send_lock=anyio.Lock(),
        native_turn_pending=False,
        native_codex=native,
        model_resolution=resolve_model_without_redirect("test", None),
        prohibit_fast_mode=False,
    )

    events = [json.loads(outgoing.get_nowait()["text"]) for _ in range(outgoing.qsize())]
    if native:
        assert events[0] == {
            "type": "codex.rate_limits",
            "rate_limits": {
                "primary": {"used_percent": 25.0, "window_minutes": 300, "reset_at": None},
                "secondary": None,
            },
        }
        events = events[1:]
    assert [event["type"] for event in events] == ["response.completed"]


@pytest.mark.parametrize("native", [False, True])
async def test_source_turn_keeps_native_client_alive_until_its_stream(monkeypatch, native):
    incoming, outgoing = asyncio.Queue(), asyncio.Queue()
    await incoming.put({"type": "websocket.connect"})
    websocket = WebSocket({"type": "websocket", "path": "/v1/responses", "headers": []}, incoming.get, outgoing.put)
    await websocket.accept()
    await outgoing.get()
    settings = bridge.get_settings().model_copy(update={"sse_keepalive_interval_seconds": 0.01})
    monkeypatch.setattr(bridge, "get_settings", lambda: settings)

    async def body():
        yield 'data: {"type":"response.completed","response":{"id":"resp_src","status":"completed"}}\n\n'

    async def slow_open(*args, **kwargs):
        await asyncio.sleep(0.1)
        return StreamingResponse(body())

    source = Mock(spec=ModelSource)
    monkeypatch.setattr(bridge, "select_responses_model_source", AsyncMock(return_value=(source, "test")))
    monkeypatch.setattr(api, "responses" if native else "v1_responses", slow_open)
    service = Mock(spec=ProxyService)
    service._refresh_websocket_api_key_policy = AsyncMock(return_value=None)
    await bridge.handle_source_frame(
        websocket,
        bridge.SourceWebSocketReceiver(websocket),
        {"type": "response.create", "model": "test", "input": "Hi"},
        service=service,
        api_key=None,
        send_lock=anyio.Lock(),
        native_turn_pending=False,
        native_codex=native,
        model_resolution=resolve_model_without_redirect("test", None),
        prohibit_fast_mode=False,
    )

    events = [json.loads(outgoing.get_nowait()["text"]) for _ in range(outgoing.qsize())]
    assert events[-1]["type"] == "response.completed"
    keepalives = events[:-1]
    if native:
        assert len(keepalives) >= 2
        assert {(event["type"], event["status"]) for event in keepalives} == {
            ("codex.keepalive", "pending_response_created")
        }
    else:
        assert keepalives == []


async def test_disconnect_while_sending_closes_the_stream_once(monkeypatch):
    incoming = asyncio.Queue()
    sending = asyncio.Event()
    await incoming.put({"type": "websocket.connect"})

    async def stalled_send(message):
        if message["type"] == "websocket.send":
            sending.set()
            await asyncio.Event().wait()

    websocket = WebSocket({"type": "websocket", "path": "/v1/responses", "headers": []}, incoming.get, stalled_send)
    await websocket.accept()
    closes = 0

    async def body():
        nonlocal closes
        try:
            while True:
                yield 'data: {"type":"response.output_text.delta","delta":"Hi"}\n\n'
        finally:
            # Settlement takes several loop turns, during which a second closer would collide.
            await asyncio.sleep(0.02)
            closes += 1

    source = Mock(spec=ModelSource)
    monkeypatch.setattr(bridge, "select_responses_model_source", AsyncMock(return_value=(source, "test")))
    monkeypatch.setattr(api, "v1_responses", AsyncMock(return_value=StreamingResponse(body())))
    service = Mock(spec=ProxyService)
    service._refresh_websocket_api_key_policy = AsyncMock(return_value=None)
    loop = asyncio.get_running_loop()
    loop_errors = []
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: loop_errors.append(context))
    turn = asyncio.create_task(
        bridge.handle_source_frame(
            websocket,
            bridge.SourceWebSocketReceiver(websocket),
            {"type": "response.create", "model": "test", "input": "Hi"},
            service=service,
            api_key=None,
            send_lock=anyio.Lock(),
            native_turn_pending=False,
            native_codex=False,
            model_resolution=resolve_model_without_redirect("test", None),
            prohibit_fast_mode=False,
        )
    )
    try:
        await asyncio.wait_for(sending.wait(), 2)
        await incoming.put({"type": "websocket.disconnect", "code": 1000})
        assert await asyncio.wait_for(turn, 2) is True
        await asyncio.sleep(0.05)
        gc.collect()
        await asyncio.sleep(0)
        assert closes == 1
        assert loop_errors == []
    finally:
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)
        loop.set_exception_handler(previous_handler)


@pytest.mark.parametrize("external_cancel", [False, True])
async def test_disconnect_closes_owned_stream_and_preserves_outer_cancellation(monkeypatch, external_cancel):
    incoming = asyncio.Queue()
    outgoing = asyncio.Queue()
    await incoming.put({"type": "websocket.connect"})
    websocket = WebSocket({"type": "websocket", "path": "/v1/responses", "headers": []}, incoming.get, outgoing.put)
    await websocket.accept()
    await outgoing.get()
    started = asyncio.Event()
    closed = asyncio.Event()

    async def body():
        try:
            started.set()
            await asyncio.Event().wait()
            yield "data: {}\n\n"
        finally:
            closed.set()

    async def route(*args, **kwargs):
        return StreamingResponse(body())

    source = Mock(spec=ModelSource)
    monkeypatch.setattr(bridge, "select_responses_model_source", AsyncMock(return_value=(source, "test")))
    monkeypatch.setattr(api, "v1_responses", route)
    service = Mock(spec=ProxyService)
    service._refresh_websocket_api_key_policy = AsyncMock(return_value=None)
    receiver = bridge.SourceWebSocketReceiver(websocket)
    turn = asyncio.create_task(
        bridge.handle_source_frame(
            websocket,
            receiver,
            {"type": "response.create", "model": "test", "input": "Hi"},
            service=service,
            api_key=None,
            send_lock=anyio.Lock(),
            native_turn_pending=False,
            native_codex=False,
            model_resolution=resolve_model_without_redirect("test", None),
            prohibit_fast_mode=False,
        )
    )
    try:
        await asyncio.wait_for(started.wait(), 2)
        if external_cancel:
            turn.cancel()
            with pytest.raises(asyncio.CancelledError):
                await turn
        else:
            await incoming.put({"type": "websocket.disconnect", "code": 1000})
            assert await asyncio.wait_for(turn, 2) is True
            assert receiver.pending is not None
            assert receiver.pending["type"] == "websocket.disconnect"
        assert closed.is_set()
    finally:
        if not turn.done():
            turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)
