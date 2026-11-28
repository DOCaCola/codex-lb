import json
import logging

import pytest

from app.core.clients.proxy import UPSTREAM_RESPONSE_CREATE_MAX_BYTES
from app.modules.proxy import service as proxy_service
from app.modules.proxy._service import response_create as response_create_module


def _request_state() -> proxy_service._WebSocketRequestState:
    return proxy_service._WebSocketRequestState(
        request_id="req_size_warning",
        model="gpt-6.2-astra",
        service_tier=None,
        reasoning_effort=None,
        api_key_reservation=None,
        started_at=0.0,
        awaiting_response_created=True,
    )


def _text(size: int) -> str:
    envelope = json.dumps({"type": "response.create", "input": ""}, separators=(",", ":"))
    return envelope.replace('""', '"' + "x" * (size - len(envelope)) + '"')


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.getMessage().startswith("Large response.create")]


def test_body_beyond_the_websocket_ceiling_does_not_warn(monkeypatch, caplog):
    monkeypatch.setattr(response_create_module, "responses_body_limit_bytes", lambda: 256 * 1024 * 1024)
    state = _request_state()
    state.request_text = _text(UPSTREAM_RESPONSE_CREATE_MAX_BYTES + 1024)

    with caplog.at_level(logging.WARNING):
        response_create_module._enforce_response_create_size_limit(state)

    assert _warnings(caplog) == []


def test_body_near_the_limit_warns_once_per_request(monkeypatch, caplog):
    monkeypatch.setattr(response_create_module, "responses_body_limit_bytes", lambda: 1000)
    state = _request_state()

    with caplog.at_level(logging.WARNING):
        for size in (850, 900, 905):
            state.request_text = _text(size)
            response_create_module._enforce_response_create_size_limit(state)

    (warning,) = _warnings(caplog)
    assert "bytes=850 limit=1000" in warning


def test_body_below_the_warning_share_does_not_warn(monkeypatch, caplog):
    monkeypatch.setattr(response_create_module, "responses_body_limit_bytes", lambda: 1000)
    state = _request_state()
    state.request_text = _text(800)

    with caplog.at_level(logging.WARNING):
        response_create_module._enforce_response_create_size_limit(state)

    assert _warnings(caplog) == []
    assert state.near_body_limit_warned is False
