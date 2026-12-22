"""A provider's stream error must reach the client in every shape the provider sends it."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.utils.sse import frame_bare_json_error, parse_sse_data_json
from app.modules.model_sources.forwarding import SourceStreamUsageParser, SourceUsageHolder
from app.modules.proxy import api

pytestmark = pytest.mark.unit

ERROR = {"error": {"code": 502, "message": "Provider overloaded"}}
CREATED = b'event: response.created\ndata: {"type":"response.created","response":{"id":"resp_1"}}\n\n'
TAILS = {
    "bare": json.dumps(ERROR) + "\n\n",
    "pretty": json.dumps(ERROR, indent=2) + "\n\n",
    "crlf": json.dumps(ERROR, indent=2).replace("\n", "\r\n") + "\r\n\r\n",
    "done": json.dumps(ERROR) + "\ndata: [DONE]\n\n",
    "unterminated": json.dumps(ERROR),
    "typeless": f"data: {json.dumps(ERROR)}\n\n",
    "typed": f"event: error\ndata: {json.dumps({'type': 'error', **ERROR})}\n\n",
}


@pytest.mark.parametrize("mode", ["sdk", "codex", "codex-native-lifecycle"])
@pytest.mark.parametrize("tail", TAILS.values(), ids=TAILS)
async def test_source_error_reaches_the_client_as_a_failed_response(monkeypatch, mode, tail):
    monkeypatch.setattr(api, "get_settings", lambda: SimpleNamespace(sse_keepalive_interval_seconds=0))

    async def body():
        yield CREATED
        yield tail.encode()

    blocks = [
        block
        async for block in api._wrap_source_responses_public_stream(
            body(),
            enforce_openai_sdk_contract=mode == "sdk",
            preserve_native_failure_lifecycle=mode == "codex-native-lifecycle",
        )
    ]
    events = [event for block in blocks if (event := parse_sse_data_json(block)) is not None]
    failures = [event for event in events if event["type"] in ("error", "response.failed")]
    assert [event["type"] for event in failures] == ["response.failed"]
    failure: Any = failures[0]
    error = failure["response"]["error"]
    # Codex reads the code as a string and discards the whole error otherwise.
    assert (error["code"], error["message"]) == ("upstream_error", "Provider overloaded")


@pytest.mark.parametrize("tail", TAILS.values(), ids=TAILS)
def test_usage_parser_reads_the_same_error(tail):
    holder = SourceUsageHolder()
    parser = SourceStreamUsageParser(holder, response_shape="responses")
    parser.feed(CREATED + tail.encode())
    parser.finish()
    assert holder.terminal_kind == "error"
    assert holder.terminal_error_message == "Provider overloaded"


def test_bare_string_error_becomes_the_message():
    event = parse_sse_data_json(frame_bare_json_error('{"error":"model not loaded"}\n\n'))
    assert event == {"type": "error", "error": {"message": "model not loaded"}}


@pytest.mark.parametrize(
    "block",
    [
        '{"status":"ok"}\n\n',
        '{"error":null}\n\n',
        '{"error":" "}\n\n',
        '{"error":{}}\n\n',
        '{"error":\n\n',
        '{"error":{"message":"x"}}\ndata: {"type":"response.completed"}\n\n',
        'data: {"error":{"message":"x"}}\n\n',
        ": keepalive\n\n",
    ],
)
def test_other_blocks_are_unchanged(block):
    assert frame_bare_json_error(block) == block
