"""A turn that fails closed on owner loss records why its history could not move."""

from __future__ import annotations

import json
import time

import pytest

from app.core.openai.requests import ResponsesRequest
from app.core.types import JsonValue
from app.modules.proxy._service.streaming.retry import _http_owner_loss_failure_detail
from app.modules.proxy._service.support import _WebSocketRequestState
from app.modules.proxy._service.websocket.helpers import (
    _rewrite_websocket_previous_response_owner_unavailable_event,
    _websocket_owner_loss_failure_detail,
)
from app.modules.proxy.replay_safety import account_neutral_fresh_replay_refusal, owner_loss_failure_detail

_USER: dict[str, JsonValue] = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "hi"}]}


def _body(*items: JsonValue, **fields: JsonValue) -> dict[str, JsonValue]:
    return {"model": "gpt-5.4", "input": [_USER, *items], "stream": True, **fields}


def _request_state(request_body: dict[str, JsonValue]) -> _WebSocketRequestState:
    state = _WebSocketRequestState(
        request_id="req-owner-loss",
        model="gpt-5.4",
        service_tier=None,
        reasoning_effort=None,
        api_key_reservation=None,
        started_at=time.monotonic(),
    )
    state.request_text = json.dumps({"type": "response.create", **request_body})
    return state


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (_body(), None),
        (_body(previous_response_id="resp_1"), "previous_response_id"),
        (_body(stream_options={"reasoning_summary_delivery": "sequential_cutoff"}), None),
        (_body(stream_options={"include_obfuscation": False}), None),
        (_body(stream_options={"resume_from": "resp_1"}), "stream_options"),
        (_body({"type": "configuration_update"}), "input_type:configuration_update"),
        (
            _body({**_USER, "internal_chat_message_metadata_passthrough": {"turn_id": "t", "create_time": 1}}),
            "metadata:message:create_time,turn_id",
        ),
        (
            {
                "model": "gpt-5.4",
                "input": [
                    {"type": "additional_tools", "role": "developer", "tools": [{"type": "namespace", "name": "x"}]},
                    _USER,
                ],
            },
            "additional_tools:namespace",
        ),
        (
            _body({"type": "function_call", "call_id": "c1", "name": "f", "arguments": "{}", "namespace": "ns"}),
            "fields:function_call:namespace",
        ),
        (
            _body({"type": "function_call_output", "call_id": "c1", "output": "x"}),
            "unmatched_output:function_call_output",
        ),
        (_body({"type": "function_call", "call_id": "c1", "name": "f", "arguments": "{}"}), "unsettled_call"),
    ],
)
def test_refusal_names_the_first_failed_rule(payload: dict[str, JsonValue], expected: str | None) -> None:
    assert account_neutral_fresh_replay_refusal(payload) == expected


def test_refusal_never_contains_request_content() -> None:
    secret = "do-not-log-this"
    payload = _body({**_USER, "content": [{"type": "input_text", "text": secret}], "create_time": secret})
    refusal = account_neutral_fresh_replay_refusal(payload)
    assert refusal is not None
    assert secret not in refusal


def test_failure_detail_names_reason_and_refusal() -> None:
    assert owner_loss_failure_detail("owner_quota_exhausted", "unsettled_call") == (
        "owner_quota_exhausted; replay_refusal=unsettled_call"
    )
    assert owner_loss_failure_detail("owner_account_unavailable", None) == (
        "owner_account_unavailable; replay_refusal=none"
    )


def test_websocket_detail_judges_the_held_full_history() -> None:
    state = _request_state(_body(previous_response_id="resp_1"))
    assert _websocket_owner_loss_failure_detail(state, "owner_account_unavailable") == (
        "owner_account_unavailable; replay_refusal=previous_response_id"
    )

    state.fresh_upstream_request_text = json.dumps(
        {"type": "response.create", **_body({"type": "configuration_update"})}
    )
    state.fresh_upstream_request_is_retry_safe = True
    assert _websocket_owner_loss_failure_detail(state, "owner_account_unavailable") == (
        "owner_account_unavailable; replay_refusal=input_type:configuration_update"
    )


def test_websocket_owner_unavailable_rewrite_records_the_refusal() -> None:
    state = _request_state(_body(previous_response_id="resp_1"))
    _rewrite_websocket_previous_response_owner_unavailable_event(
        request_state=state,
        upstream_error_code="server_error",
        upstream_error_message="owner refused",
    )
    assert state.failure_detail_override == "owner_account_unavailable; replay_refusal=previous_response_id"


def test_http_detail_prefers_the_verified_full_history() -> None:
    anchored = ResponsesRequest.model_validate(_body(previous_response_id="resp_1", instructions=""))
    assert _http_owner_loss_failure_detail("owner_conflict", anchored, None) == (
        "owner_conflict; replay_refusal=previous_response_id"
    )
    fresh = anchored.model_copy(update={"previous_response_id": None})
    assert _http_owner_loss_failure_detail("owner_conflict", anchored, fresh) == "owner_conflict; replay_refusal=none"
