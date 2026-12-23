"""A direct WebSocket reply must never reach a turn other than the one it answers."""

from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import anyio
import pytest

from app.modules.proxy import service as proxy_service
from app.modules.proxy._service.support import _WebSocketUpstreamControl
from app.modules.proxy._service.websocket import mixin as websocket_mixin_module
from tests.unit.test_proxy_utils import _make_account

pytestmark = pytest.mark.unit


def _turn(name: str, *, sent: bool = True, response_id: str | None = None, age: float = 0.0) -> Any:
    now = time.monotonic()
    return proxy_service._WebSocketRequestState(
        request_id=name,
        model="gpt-6-luna",
        service_tier=None,
        reasoning_effort=None,
        api_key_reservation=None,
        started_at=now - age,
        response_create_sent_at=now - age if sent else None,
        response_id=response_id,
        awaiting_response_created=response_id is None,
        transport="websocket",
        skip_request_log=True,
    )


def _error(code: str | None, *, error_type: str = "invalid_request_error") -> dict[str, Any]:
    error = {"type": error_type, "message": "boom"}
    return {"type": "error", "error": error if code is None else {**error, "code": code}}


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> Any:
    service = proxy_service.ProxyService(cast(Any, nullcontext()))
    monkeypatch.setattr(service, "_finalize_websocket_request_state", AsyncMock())
    monkeypatch.setattr(service, "_handle_stream_error", AsyncMock())
    return service


async def _receive(
    service: Any,
    payload: dict[str, Any],
    pending: deque[Any],
    control: _WebSocketUpstreamControl,
    *,
    transport: str = "websocket",
) -> str:
    account = _make_account("acc_direct_replies")
    return await service._process_upstream_websocket_text(
        json.dumps(payload),
        account=account,
        account_id_value=account.id,
        pending_requests=pending,
        pending_lock=anyio.Lock(),
        api_key=None,
        upstream_control=control,
        response_create_gate=asyncio.Semaphore(1),
        upstream_transport=transport,
    )


@pytest.mark.parametrize("response_id", [None, "resp_first"])
@pytest.mark.parametrize("code", ["invalid_response", None])
async def test_error_naming_no_response_retires_the_socket(service, code, response_id) -> None:
    pending = deque([_turn("first", response_id=response_id)])
    control = _WebSocketUpstreamControl()

    await _receive(service, _error(code), pending, control)

    assert not pending
    assert control.reconnect_requested
    assert control.retire_after_drain


async def test_socket_is_ruled_out_before_the_next_send_is_admitted(service) -> None:
    pending = deque([_turn("first")])
    control = _WebSocketUpstreamControl()
    retired_at_finalization: list[bool] = []

    async def finalize(*_args: object, **_kwargs: object) -> None:
        # The finalizer releases the create gate that the next turn waits for.
        retired_at_finalization.append(control.reconnect_requested)

    service._finalize_websocket_request_state = finalize
    await _receive(service, _error("invalid_response"), pending, control)

    assert retired_at_finalization == [True]


@pytest.mark.parametrize(
    ("payload", "response_id"),
    [
        (_error("invalid_image"), None),
        (
            {"type": "response.failed", "response": {"id": "resp_first", "error": {"code": "x", "message": "boom"}}},
            "resp_first",
        ),
    ],
    ids=["input-refusal", "named-terminal"],
)
async def test_final_terminal_keeps_the_socket(service, payload, response_id) -> None:
    pending = deque([_turn("first", response_id=response_id)])
    control = _WebSocketUpstreamControl()

    await _receive(service, payload, pending, control)

    assert not pending
    assert not control.reconnect_requested


async def test_input_refusal_after_created_retires_the_socket(service) -> None:
    control = _WebSocketUpstreamControl()

    await _receive(service, _error("invalid_image"), deque([_turn("first", response_id="resp_first")]), control)

    assert control.reconnect_requested


async def test_failed_http_exchange_keeps_the_socket_when_it_is_the_only_turn(service) -> None:
    control = _WebSocketUpstreamControl()

    await _receive(service, _error(None), deque([_turn("first")]), control, transport="http")

    assert not control.reconnect_requested


async def test_failed_http_exchange_retires_the_socket_beside_another_turn(service) -> None:
    # The error may belong to either turn, so a socket reply can still be owed.
    pending = deque([_turn("over_http", response_id="resp_http"), _turn("on_socket")])
    control = _WebSocketUpstreamControl()

    await _receive(service, _error(None), pending, control, transport="http")

    assert len(pending) == 1
    assert control.reconnect_requested


async def test_late_reply_is_not_given_to_an_unsent_turn(service) -> None:
    unsent = _turn("second", sent=False)
    pending = deque([unsent])
    control = _WebSocketUpstreamControl()

    await _receive(service, {"type": "response.created", "response": {"id": "resp_first"}}, pending, control)

    assert unsent.response_id is None
    assert list(pending) == [unsent]


async def test_error_ends_the_streaming_turn_and_not_an_unsent_one(service) -> None:
    unsent = _turn("second", sent=False)
    pending = deque([_turn("first", response_id="resp_first"), unsent])

    await _receive(service, _error("invalid_response"), pending, _WebSocketUpstreamControl())

    assert list(pending) == [unsent]


async def _relay(service: Any, upstream: Any, pending: deque[Any], control: Any, *, budget: float = 60.0) -> None:
    downstream = SimpleNamespace(send_text=AsyncMock(), send_bytes=AsyncMock(), close=AsyncMock())
    account = _make_account("acc_direct_replies")
    await asyncio.wait_for(
        service._relay_upstream_websocket_messages(
            cast(Any, downstream),
            upstream,
            account=account,
            account_id_value=account.id,
            pending_requests=pending,
            pending_lock=anyio.Lock(),
            client_send_lock=anyio.Lock(),
            api_key=None,
            upstream_control=control,
            response_create_gate=asyncio.Semaphore(1),
            proxy_request_budget_seconds=budget,
            stream_idle_timeout_seconds=600.0,
            downstream_activity=proxy_service._DownstreamWebSocketActivity(),
        ),
        timeout=5.0,
    )


async def _never() -> Any:
    await asyncio.Event().wait()


async def test_an_unsent_turn_does_not_keep_a_retired_socket_open(service) -> None:
    unsent = _turn("second", sent=False)
    pending = deque([_turn("first"), unsent])
    control = _WebSocketUpstreamControl()
    frame = SimpleNamespace(kind="text", text=json.dumps(_error("invalid_response")), data=None)
    upstream = SimpleNamespace(
        receive=AsyncMock(side_effect=[frame, AssertionError("read past the retirement")]), close=AsyncMock()
    )

    await _relay(service, upstream, pending, control)

    upstream.close.assert_awaited_once()
    assert list(pending) == [unsent]
    # The sender moves it to the next socket.
    claimed = await websocket_mixin_module._claim_unsent_websocket_request_for_reconnect(
        unsent, pending_requests=pending, pending_lock=anyio.Lock(), upstream_control=control
    )
    assert claimed == (unsent, None)


async def test_an_expired_turn_retires_its_socket(service) -> None:
    pending = deque([_turn("first", age=61.0)])
    control = _WebSocketUpstreamControl()
    upstream = SimpleNamespace(receive=_never, close=AsyncMock())

    await _relay(service, upstream, pending, control)

    assert not pending
    assert control.reconnect_requested
    upstream.close.assert_awaited_once()


async def test_a_turn_that_expires_unsent_keeps_the_socket(service) -> None:
    pending = deque([_turn("first", sent=False, age=61.0)])
    control = _WebSocketUpstreamControl()

    await service._fail_expired_pending_websocket_requests(
        account_id_value="acc_direct_replies",
        pending_requests=pending,
        pending_lock=anyio.Lock(),
        upstream_control=control,
        request_budget_seconds=60.0,
        error_code="upstream_request_timeout",
        error_message="Proxy request budget exhausted",
        api_key=None,
    )

    assert not pending
    assert not control.reconnect_requested
