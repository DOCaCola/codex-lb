import json
from copy import deepcopy

import pytest

from app.core.openai.requests import ResponsesRequest
from app.modules.proxy._service.websocket.helpers import (
    _project_websocket_full_resend_for_replay,
    _websocket_request_text_is_account_neutral_fresh_replay,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("lite", "reasoning", "expected"),
    [
        (True, {"context": "all_turns", "effort": "high"}, True),
        # Context-enabled requests support reasoning.context="all_turns" across Lite and standard payloads.
        (False, {"context": "all_turns"}, True),
        (True, {"context": "last_turn"}, False),
        (True, {"context": {"id": "rs_owner"}}, False),
        (True, {"context": "all_turns", "unknown": "value"}, False),
    ],
)
def test_websocket_lite_replay_accepts_only_canonical_context(lite, reasoning, expected):
    items = [{"role": "user", "content": "hello"}]
    if lite:
        items.insert(0, {"type": "additional_tools", "role": "developer", "tools": []})
    payload = {"type": "response.create", "model": "gpt-5.4", "input": items, "reasoning": reasoning}
    assert _websocket_request_text_is_account_neutral_fresh_replay(json.dumps(payload)) is expected


@pytest.mark.parametrize("unsafe", [None, "missing_reply", "unpaired_call", "file", "prompt", "unknown_type"])
def test_full_resend_projection_preserves_content_and_rejects_unsafe_replay(unsafe: str | None) -> None:
    """Project response-owned fields only when the complete payload remains portable."""
    user = {"role": "user", "content": "hello"}
    call = {"type": "function_call", "id": "fc_owner", "call_id": "call_1", "name": "read", "arguments": "{}"}
    output = {"type": "function_call_output", "call_id": "call_1", "output": "file contents"}
    assistant = {
        "type": "message",
        "id": "msg_owner",
        "role": "assistant",
        "content": [{"type": "output_text", "text": "Done"}],
    }
    follow_up = {"role": "user", "content": "continue"}
    items = [
        user,
        {"type": "reasoning", "id": "rs_owner", "encrypted_content": "ciphertext", "summary": []},
        call,
        output,
        assistant,
        follow_up,
    ]
    if unsafe == "missing_reply":
        items.remove(assistant)
    elif unsafe == "unpaired_call":
        items.remove(output)
    elif unsafe == "file":
        follow_up["content"] = [{"type": "input_file", "file_id": "file_owner"}]
    payload = ResponsesRequest.model_validate(
        {
            "type": "unknown" if unsafe == "unknown_type" else "response.create",
            "model": "gpt-5.4",
            "instructions": "",
            "input": items,
            **({"prompt": {"id": "pmpt_owner"}} if unsafe == "prompt" else {}),
        }
    )
    payload = dict(payload.to_replay_safety_payload())
    original = deepcopy(payload)

    projected = _project_websocket_full_resend_for_replay(payload, stored_count=1)

    assert payload == original
    if unsafe is not None:
        assert projected is None
    else:
        assert projected is not None
        assert projected["input"] == [
            user,
            {key: value for key, value in call.items() if key != "id"},
            output,
            {key: value for key, value in assistant.items() if key != "id"},
            follow_up,
        ]


def test_codex_full_resend_projection_keeps_codex_labels_on_the_wire() -> None:
    metadata = {
        "turn_id": "01a2b1ea-c4e4-7b13-884a-e64b56169c40",
        "create_time": 1798281284.3,
        "content_item_metadata": [{"provenance": {"type": "harness", "hook": False}}],
    }
    question = {
        "type": "message",
        "role": "user",
        "content": [{"type": "input_text", "text": "hello"}],
        "internal_chat_message_metadata_passthrough": metadata,
    }
    effort_change = {"type": "configuration_update", "reasoning": {"effort": "high"}}
    answer = {
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": "Done", "annotations": [], "logprobs": []}],
    }
    follow_up = {**question, "content": [{"type": "input_text", "text": "continue"}]}
    payload = {
        "type": "response.create",
        "model": "gpt-5.4",
        "input": [question, {**answer, "id": f"msg_{'0123456789' * 5}"}, effort_change, follow_up],
        "reasoning": {"context": "all_turns"},
    }

    projected = _project_websocket_full_resend_for_replay(payload, stored_count=1)

    assert projected is not None
    assert projected["input"] == [question, answer, effort_change, follow_up]
    assert _project_websocket_full_resend_for_replay({**payload, "reasoning": {}}, stored_count=1) is None
