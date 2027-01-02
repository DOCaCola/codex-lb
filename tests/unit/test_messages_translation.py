from __future__ import annotations

import base64
import json

import pytest

from app.core.messages.alias import ModelSelection, decode_discovery_alias, discovery_alias
from app.core.messages.envelope import ReasoningEnvelope, seal_reasoning, strip_proxy_thinking
from app.core.messages.errors import MessagesRequestError, anthropic_error
from app.core.messages.stream import MessagesStreamProjector, aggregate_message
from app.core.messages.tokens import estimate_input_tokens
from app.core.messages.translate import (
    MessagesIdentity,
    messages_identity,
    tool_alias,
    translate_messages_request,
)
from app.core.openai.v1_requests import V1ResponsesRequest

KEY = b"k" * 32
MODEL = "gpt-6.1-sol"
SESSION = MessagesIdentity(session_id="11111111-1111-4111-8111-111111111111", agent_id="main")
LONG_NAME = "mcp__" + "very_long_server_name_" * 3 + "__lookup"
GPT6_LEVELS = ("low", "medium", "high", "xhigh", "max", "ultra")
GPT55_LEVELS = ("low", "medium", "high", "xhigh")
GLM_LEVELS = ("low", "high", "max")


def _translate(
    body: dict,
    *,
    identity: MessagesIdentity = SESSION,
    model: str = MODEL,
    fast: bool = False,
    reasoning_levels: tuple[str, ...] = (),
):
    return translate_messages_request(
        {"model": model, **body},
        model=model,
        fast=fast,
        identity=identity,
        envelope_key=KEY,
        reasoning_levels=reasoning_levels,
    )


def _signature(model: str = MODEL, item_id: str = "rs_1", encrypted: str = "enc-1") -> str:
    return seal_reasoning(ReasoningEnvelope(model=model, item_id=item_id, encrypted_content=encrypted), KEY)


def test_claude_code_output_limit_reaches_the_upstream_payload():
    translated = _translate({"messages": [{"role": "user", "content": "hi"}], "max_tokens": 4096})

    upstream = V1ResponsesRequest.model_validate(translated.payload).to_responses_request().to_payload()

    assert upstream["max_output_tokens"] == 4096


def test_claude_code_one_token_probe_meets_the_codex_backend_minimum():
    translated = _translate({"messages": [{"role": "user", "content": "quota"}], "max_tokens": 1})

    upstream = V1ResponsesRequest.model_validate(translated.payload).to_responses_request().to_payload()

    assert upstream["max_output_tokens"] == 16


def _tool_search_output(content: list) -> object:
    translated = _translate(
        {
            "tools": [
                {"name": "ToolSearch", "input_schema": {"type": "object"}},
                {"name": "Read", "input_schema": {"type": "object"}, "defer_loading": True},
                {"name": LONG_NAME, "input_schema": {"type": "object"}, "defer_loading": True},
            ],
            "messages": [
                {"role": "user", "content": "Find tools"},
                {
                    "role": "assistant",
                    "content": [{"type": "tool_use", "id": "toolu_1", "name": "ToolSearch", "input": {"q": "read"}}],
                },
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": content}]},
            ],
        }
    )
    assert all("defer_loading" not in tool for tool in translated.payload["tools"])
    (output,) = [item for item in translated.payload["input"] if item["type"] == "function_call_output"]
    return output["output"]


def test_tool_search_references_become_loaded_tool_markers():
    assert _tool_search_output(
        [{"type": "tool_reference", "tool_name": "Read"}, {"type": "tool_reference", "tool_name": LONG_NAME}]
    ) == [
        {"type": "input_text", "text": "Tool loaded: Read\n"},
        {"type": "input_text", "text": f"Tool loaded: {tool_alias(LONG_NAME)}\n"},
    ]


def test_tool_reference_markers_keep_order_and_line_separation_with_text():
    assert _tool_search_output(
        [
            {"type": "text", "text": "Found:"},
            {"type": "tool_reference", "tool_name": "Read"},
            {"type": "text", "text": "Done"},
        ]
    ) == [
        {"type": "input_text", "text": "Found:"},
        {"type": "input_text", "text": "\nTool loaded: Read\n"},
        {"type": "input_text", "text": "Done"},
    ]


@pytest.mark.parametrize("reference", [{"type": "tool_reference"}, {"type": "tool_reference", "tool_name": ""}])
def test_tool_reference_without_a_name_is_rejected(reference):
    with pytest.raises(MessagesRequestError, match="tool_reference blocks require a tool_name"):
        _tool_search_output([reference])


def _forged_signature() -> str:
    encoded = _signature()[5:]
    body = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
    body["id"] = "rs_2"
    return "clb1:" + base64.urlsafe_b64encode(json.dumps(body).encode()).decode()


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ({"content": "exit code 1", "is_error": True}, "[tool error] exit code 1"),
        ({"is_error": True}, "[tool error]"),
        ({"content": "", "is_error": True}, "[tool error]"),
        ({"content": [], "is_error": True}, "[tool error]"),
        (
            {"content": [{"type": "text", "text": "denied"}], "is_error": True},
            [{"type": "input_text", "text": "[tool error]\n"}, {"type": "input_text", "text": "denied"}],
        ),
        ({"content": "done", "is_error": False}, "done"),
        ({"content": "done"}, "done"),
    ],
)
def test_failed_tool_results_are_marked(result, expected):
    payload = _translate(
        {
            "messages": [
                {"role": "user", "content": "Run it"},
                {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", **result}]},
            ]
        }
    ).payload
    assert payload["input"][-1] == {"type": "function_call_output", "call_id": "toolu_1", "output": expected}


@pytest.mark.parametrize(
    ("domains", "expected"),
    [
        ({"blocked_domains": ["spam.test"]}, {"filters": {"blocked_domains": ["spam.test"]}}),
        (
            {"allowed_domains": ["example.test"], "blocked_domains": []},
            {"filters": {"allowed_domains": ["example.test"]}},
        ),
        ({"allowed_domains": [], "blocked_domains": []}, {}),
    ],
)
def test_web_search_domain_filters(domains, expected):
    payload = _translate(
        {
            "messages": [{"role": "user", "content": "Hi"}],
            "tools": [{"type": "web_search_20250305", "name": "web_search", **domains}],
        }
    ).payload
    assert payload["tools"] == [{"type": "web_search", **expected}]


def test_system_tools_and_history_translation():
    translated = _translate(
        {
            "system": [
                {"type": "text", "text": "x-anthropic-billing-header: cc_version=2.1"},
                {"type": "text", "text": "You are Claude Code.", "cache_control": {"type": "ephemeral"}},
                {"type": "text", "text": "Project rules."},
            ],
            "tools": [
                {
                    "name": LONG_NAME,
                    "description": "Lookup",
                    "input_schema": {
                        "$schema": "https://json-schema.org/draft/2020-12/schema",
                        "type": "object",
                        "properties": {"q": {"type": "string", "pattern": "^\\p{L}+$"}},
                    },
                    "cache_control": {"type": "ephemeral"},
                    "defer_loading": True,
                }
            ],
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Read this"},
                        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}},
                        {
                            "type": "document",
                            "title": "spec.pdf",
                            "source": {"type": "base64", "media_type": "application/pdf", "data": "JVBE"},
                        },
                    ],
                },
                {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "plan", "signature": _signature()},
                        {"type": "text", "text": "Looking."},
                        {"type": "tool_use", "id": "toolu_" + "x" * 70, "name": LONG_NAME, "input": {"q": "a"}},
                    ],
                },
                {"role": "system", "content": "Reminder"},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "toolu_" + "x" * 70,
                            "content": [
                                {"type": "text", "text": "found"},
                                {"type": "image", "source": {"type": "url", "url": "https://example.test/a.png"}},
                            ],
                        },
                        {"type": "text", "text": "Continue"},
                    ],
                },
            ],
            "max_tokens": 4096,
            "temperature": 1,
            "metadata": {"user_id": "opaque"},
            "context_management": {"edits": []},
        }
    )
    payload = translated.payload
    assert payload["instructions"] == ""
    assert payload["store"] is False and payload["stream"] is True
    assert payload["include"] == ["reasoning.encrypted_content"]
    assert payload["max_output_tokens"] == 4096 and payload["temperature"] == 1
    assert "metadata" not in payload and "context_management" not in payload
    alias = tool_alias(LONG_NAME)
    assert len(alias) == 64 and translated.tool_names == {alias: LONG_NAME}
    assert payload["tools"] == [
        {
            "type": "function",
            "name": alias,
            "parameters": {"type": "object", "properties": {"q": {"type": "string"}}},
            "strict": False,
            "description": "Lookup",
        }
    ]
    assert payload["tool_choice"] == "auto" and payload["parallel_tool_calls"] is True
    call_id = tool_alias("toolu_" + "x" * 70)
    assert payload["input"] == [
        {
            "type": "message",
            "role": "developer",
            "content": [
                {"type": "input_text", "text": "You are Claude Code."},
                {"type": "input_text", "text": "Project rules."},
            ],
        },
        {
            "type": "message",
            "role": "user",
            "content": [
                {"type": "input_text", "text": "Read this"},
                {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
                {"type": "input_file", "filename": "spec.pdf", "file_data": "data:application/pdf;base64,JVBE"},
            ],
        },
        {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "enc-1"},
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Looking."}]},
        {"type": "function_call", "call_id": call_id, "name": alias, "arguments": '{"q":"a"}'},
        {
            "type": "function_call_output",
            "call_id": call_id,
            "output": [
                {"type": "input_text", "text": "found"},
                {"type": "input_image", "image_url": "https://example.test/a.png"},
            ],
        },
        {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "Reminder"}]},
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Continue"}]},
    ]


def _tool(name: str) -> dict:
    return {"name": name, "input_schema": {"type": "object", "properties": {}}}


def _reference(change: str, name: str) -> dict:
    return {"type": change, "tool": {"type": "tool_reference", "name": name}}


def _definition(name: str) -> dict:
    return {"type": "tool_addition", "tool": {"type": "tool_definition", "definition": _tool(name)}}


def _tool_names(payload: dict) -> list[str]:
    return [tool["name"] for tool in payload.get("tools", [])]


def test_mid_conversation_tool_changes_edit_the_top_level_tools():
    translated = _translate(
        {
            "tools": [_tool("Read"), _tool("Bash"), {**_tool("mcp__docs__search"), "defer_loading": True}],
            "messages": [
                {"role": "user", "content": "Start"},
                {"role": "assistant", "content": [{"type": "tool_use", "id": "call_1", "name": "Bash", "input": {}}]},
                {
                    "role": "system",
                    "content": [
                        {"type": "text", "text": "Tools changed"},
                        _reference("tool_removal", "Bash"),
                        _definition(LONG_NAME),
                        _reference("tool_removal", "Read"),
                    ],
                },
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call_1", "content": "ok"}]},
                {"role": "system", "content": [_reference("tool_addition", "Read")], "clear_at": "never"},
                {"role": "user", "content": "Continue"},
            ],
        }
    )
    payload = translated.payload
    alias = tool_alias(LONG_NAME)
    assert _tool_names(payload) == ["Read", "mcp__docs__search", alias]
    assert translated.tool_names == {alias: LONG_NAME}
    assert [item.get("role") or item["type"] for item in payload["input"]] == [
        "user",
        "function_call",
        "function_call_output",
        "developer",
        "user",
    ]
    assert payload["input"][3]["content"] == [{"type": "input_text", "text": "Tools changed"}]


def test_inline_definition_replaces_a_declaration_in_place():
    replacement = {**_tool("Read"), "description": "Read v2"}
    translated = _translate(
        {
            "tools": [_tool("Read"), _tool("Bash")],
            "messages": [
                {"role": "user", "content": "Start"},
                {
                    "role": "system",
                    "content": [
                        {"type": "tool_addition", "tool": {"type": "tool_definition", "definition": replacement}}
                    ],
                },
            ],
        }
    )
    tools = translated.payload["tools"]
    assert _tool_names(translated.payload) == ["Read", "Bash"]
    assert tools[0]["description"] == "Read v2"
    assert translated.payload["input"] == [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Start"}]}
    ]


def test_tools_added_only_mid_conversation_set_tool_choice():
    translated = _translate(
        {"messages": [{"role": "user", "content": "Start"}, {"role": "system", "content": [_definition("Read")]}]}
    )
    assert _tool_names(translated.payload) == ["Read"]
    assert translated.payload["tool_choice"] == "auto"


def test_turn_scoped_system_messages_drop_once_a_later_user_message_exists():
    def reminder(text: str) -> dict:
        return {"role": "system", "clear_at": "next_user_message", "content": text}

    translated = _translate(
        {
            "tools": [_tool("Bash")],
            "messages": [
                {"role": "user", "content": "Start"},
                reminder("expired by text"),
                {"role": "assistant", "content": [{"type": "tool_use", "id": "call_1", "name": "Bash", "input": {}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call_1", "content": "ok"}]},
                reminder("expired by tool result"),
                {"role": "assistant", "content": "Done"},
                {"role": "system", "clear_at": "never", "content": "kept permanently"},
                {"role": "user", "content": "Continue"},
                reminder("current turn"),
            ],
        }
    )
    developer_texts = [
        item["content"][0]["text"] for item in translated.payload["input"] if item.get("role") == "developer"
    ]
    assert developer_texts == ["kept permanently", "current turn"]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (
            {"messages": [{"role": "system", "content": [_reference("tool_addition", "Missing")]}]},
            "Tool reference 'Missing' does not name a declared tool",
        ),
        (
            {
                "tools": [_tool("Read")],
                "messages": [
                    {"role": "system", "clear_at": "next_user_message", "content": [_reference("tool_removal", "Read")]}
                ],
            },
            "Tool changes require a system message without a clear_at scope",
        ),
        (
            {"messages": [{"role": "system", "clear_at": "next_turn", "content": "Reminder"}]},
            "clear_at must be 'next_user_message' or 'never'",
        ),
        ({"tools": [_tool("Read"), _tool("Read")], "messages": []}, "Tool 'Read' is declared more than once"),
        (
            {"messages": [{"role": "user", "content": [_definition("Read")]}]},
            "Content block type 'tool_addition' is not supported in user messages",
        ),
    ],
)
def test_invalid_tool_changes_are_rejected(body: dict, message: str):
    with pytest.raises(MessagesRequestError, match=message):
        _translate(body)


def test_foreign_and_other_model_thinking_and_search_replay_are_omitted():
    translated = _translate(
        {
            "messages": [
                {"role": "user", "content": "Hi"},
                {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "a", "signature": _signature(model="gpt-6-astra")},
                        {"type": "thinking", "thinking": "b", "signature": "EqQBClaudeSignature"},
                        {"type": "thinking", "thinking": "c", "signature": ""},
                        {"type": "redacted_thinking", "data": "opaque"},
                        {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "input": {"query": "q"}},
                        {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_1", "content": []},
                        {"type": "text", "text": "Answer"},
                    ],
                },
            ]
        }
    )
    assert translated.payload["input"] == [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Hi"}]},
        {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Answer"}]},
    ]


@pytest.mark.parametrize(
    "signature",
    ["clb1:not-base64!", "clb1:" + _signature()[5:-4] + "AAAA", _forged_signature()],
)
def test_forged_or_malformed_envelope_is_rejected(signature):
    with pytest.raises(MessagesRequestError):
        _translate(
            {
                "messages": [
                    {"role": "user", "content": "Hi"},
                    {"role": "assistant", "content": [{"type": "thinking", "thinking": "", "signature": signature}]},
                ]
            }
        )


def test_native_path_strips_proxy_thinking_and_empty_assistant_messages():
    body = {
        "messages": [
            {"role": "user", "content": "Hi"},
            {"role": "assistant", "content": [{"type": "thinking", "thinking": "a", "signature": _signature()}]},
            {"role": "user", "content": "Again"},
            {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "b", "signature": _signature()},
                    {"type": "thinking", "thinking": "c", "signature": "EqQBClaude"},
                    {"type": "text", "text": "Done"},
                ],
            },
        ]
    }
    strip_proxy_thinking(body)
    assert body["messages"] == [
        {"role": "user", "content": "Hi"},
        {"role": "user", "content": "Again"},
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "c", "signature": "EqQBClaude"},
                {"type": "text", "text": "Done"},
            ],
        },
    ]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"stop_sequences": ["END"]}, "stop_sequences"),
        ({"top_k": 5}, "top_k"),
        ({"mcp_servers": [{"type": "url", "url": "https://mcp.test"}]}, "mcp_servers"),
        ({"tools": [{"type": "code_execution_20250825", "name": "code_execution"}]}, "code_execution_20250825"),
    ],
)
def test_fields_without_responses_equivalent_are_rejected(body, message):
    with pytest.raises(MessagesRequestError, match=message):
        _translate({"messages": [{"role": "user", "content": "Hi"}], **body})


def test_tool_choice_web_search_and_controls():
    translated = _translate(
        {
            "messages": [{"role": "user", "content": "Hi"}],
            "tools": [
                {"type": "web_search_20250305", "name": "web_search", "allowed_domains": ["example.test"]},
                {"name": "Read", "input_schema": {"type": "object"}},
            ],
            "tool_choice": {"type": "tool", "name": "web_search", "disable_parallel_tool_use": True},
            "output_config": {
                "effort": "HIGH",
                "format": {"type": "json_schema", "schema": {"type": "object", "properties": {"a": {}}}},
            },
            "speed": "fast",
        }
    )
    payload = translated.payload
    assert payload["tools"][0] == {"type": "web_search", "filters": {"allowed_domains": ["example.test"]}}
    assert payload["tools"][1]["parameters"] == {"type": "object", "properties": {}}
    assert payload["include"] == ["reasoning.encrypted_content", "web_search_call.action.sources"]
    assert payload["tool_choice"] == {"type": "web_search"}
    assert payload["parallel_tool_calls"] is False
    assert payload["reasoning"] == {"effort": "high", "summary": "auto"}
    assert payload["text"]["format"]["strict"] is False
    assert payload["service_tier"] == "priority"
    for choice, expected in (
        ({"type": "any"}, "required"),
        ({"type": "none"}, "none"),
        ({"type": "tool", "name": "Read"}, {"type": "function", "name": "Read"}),
    ):
        body = {"messages": [{"role": "user", "content": "Hi"}], "tools": [{"name": "Read"}], "tool_choice": choice}
        assert _translate(body).payload["tool_choice"] == expected


@pytest.mark.parametrize(
    ("thinking", "expected"),
    [
        ({"type": "enabled", "budget_tokens": 512}, {"effort": "minimal", "summary": "auto"}),
        ({"type": "enabled", "budget_tokens": 1024}, {"effort": "low", "summary": "auto"}),
        ({"type": "enabled", "budget_tokens": 8000}, {"effort": "medium", "summary": "auto"}),
        ({"type": "enabled", "budget_tokens": 24576}, {"effort": "high", "summary": "auto"}),
        ({"type": "enabled", "budget_tokens": 32000}, {"effort": "xhigh", "summary": "auto"}),
        ({"type": "disabled"}, {"effort": "none"}),
        ({"type": "adaptive"}, {"summary": "auto"}),
        ({"type": "adaptive", "display": "omitted"}, None),
    ],
)
def test_thinking_maps_to_reasoning(thinking, expected):
    payload = _translate({"messages": [{"role": "user", "content": "Hi"}], "thinking": thinking}).payload
    assert payload.get("reasoning") == expected


@pytest.mark.parametrize(
    ("body", "levels", "expected"),
    [
        # Disabled thinking: no OpenAI model accepts `none`, so the lowest level is sent.
        ({"thinking": {"type": "disabled"}}, GPT6_LEVELS, {"effort": "low"}),
        ({"thinking": {"type": "enabled", "budget_tokens": 512}}, GPT6_LEVELS, {"effort": "low", "summary": "auto"}),
        # `max` above a model's highest level falls to that level.
        ({"output_config": {"effort": "max"}}, GPT55_LEVELS, {"effort": "xhigh", "summary": "auto"}),
        ({"output_config": {"effort": "max"}}, GPT6_LEVELS, {"effort": "max", "summary": "auto"}),
        # Gaps in a source model's levels: the nearest level, the lower one on a tie.
        ({"output_config": {"effort": "medium"}}, GLM_LEVELS, {"effort": "low", "summary": "auto"}),
        ({"output_config": {"effort": "xhigh"}}, GLM_LEVELS, {"effort": "high", "summary": "auto"}),
        ({"thinking": {"type": "disabled"}}, GLM_LEVELS, {"effort": "low"}),
        # A model without declared levels and unknown efforts keep the requested value.
        ({"thinking": {"type": "disabled"}}, (), {"effort": "none"}),
        ({"output_config": {"effort": "turbo"}}, GPT6_LEVELS, {"effort": "turbo", "summary": "auto"}),
    ],
)
def test_reasoning_effort_projects_onto_model_levels(body, levels, expected):
    payload = _translate({"messages": [{"role": "user", "content": "Hi"}], **body}, reasoning_levels=levels).payload
    assert payload["reasoning"] == expected


def test_identity_scopes_prompt_cache_key():
    session = "22222222-2222-4222-8222-222222222222"
    headers = {"X-Claude-Code-Session-Id": session}
    body = {"messages": [{"role": "user", "content": "Hi"}]}
    main = messages_identity(body, headers)
    agent = messages_identity(body, {**headers, "x-claude-code-agent-id": "agent-7"})
    assert main == MessagesIdentity(session_id=session, agent_id="main")
    assert (
        _translate(body, identity=main).payload["prompt_cache_key"]
        != _translate(body, identity=agent).payload["prompt_cache_key"]
    )
    metadata = {"user_id": json.dumps({"device_id": "d", "session_id": session})}
    assert messages_identity({"metadata": metadata}, {}) == main
    assert messages_identity({"metadata": {"user_id": "opaque"}}, {}).session_id is None
    with pytest.raises(MessagesRequestError):
        messages_identity({"metadata": metadata}, {"x-claude-code-session-id": "other"})
    anonymous = MessagesIdentity(session_id=None, agent_id="main")
    first = _translate(body, identity=anonymous).payload["prompt_cache_key"]
    assert (
        first
        == _translate({"messages": [{"role": "user", "content": "Other"}]}, identity=anonymous).payload[
            "prompt_cache_key"
        ]
    )
    assert first != _translate({**body, "system": "Different"}, identity=anonymous).payload["prompt_cache_key"]


def _feed(projector: MessagesStreamProjector, events: list[dict]) -> list[dict]:
    out: list[dict] = []
    for event in events:
        out.extend(projector.feed(event))
    return out


def test_tool_turn_projection():
    alias = tool_alias(LONG_NAME)
    projector = MessagesStreamProjector(
        model=MODEL, reported_model=MODEL, tool_names={alias: LONG_NAME}, envelope_key=KEY
    )
    out = _feed(
        projector,
        [
            {"type": "response.created", "response": {"id": "resp_abc"}},
            {"type": "response.output_item.added", "item": {"id": "rs_1", "type": "reasoning"}},
            {"type": "response.reasoning_summary_text.delta", "item_id": "rs_1", "summary_index": 0, "delta": "Plan"},
            {"type": "response.reasoning_summary_text.delta", "item_id": "rs_1", "summary_index": 1, "delta": "More"},
            {
                "type": "response.output_item.done",
                "item": {"id": "rs_1", "type": "reasoning", "encrypted_content": "enc-1", "summary": []},
            },
            {"type": "response.output_item.added", "item": {"id": "msg_c", "type": "message", "phase": "commentary"}},
            {"type": "response.output_text.delta", "item_id": "msg_c", "delta": "Checking"},
            {"type": "response.output_item.done", "item": {"id": "msg_c", "type": "message", "content": []}},
            {
                "type": "response.output_item.added",
                "item": {"id": "fc_1", "type": "function_call", "call_id": "call_1"},
            },
            {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "delta": '{"q":'},
            {
                "type": "response.output_item.done",
                "item": {
                    "id": "fc_1",
                    "type": "function_call",
                    "call_id": "call_1",
                    "name": alias,
                    "arguments": '{"q":"a"}',
                },
            },
            {
                "type": "response.completed",
                "response": {
                    "id": "resp_abc",
                    "usage": {
                        "input_tokens": 10000,
                        "output_tokens": 50,
                        "input_tokens_details": {"cached_tokens": 8000, "cache_write_tokens": 500},
                    },
                },
            },
        ],
    )
    assert projector.message_start()["message"]["id"] == "msg_abc"
    assert [event["type"] for event in out] == [
        "content_block_start",
        "content_block_delta",
        "content_block_delta",
        "content_block_delta",
        "content_block_stop",
        "content_block_start",
        "content_block_delta",
        "content_block_stop",
        "content_block_start",
        "content_block_delta",
        "content_block_stop",
        "message_delta",
        "message_stop",
    ]
    assert out[2]["delta"] == {"type": "thinking_delta", "thinking": "\n\nMore"}
    assert out[3]["delta"]["signature"] == _signature()
    assert out[5]["content_block"]["type"] == "thinking" and out[6]["delta"]["thinking"] == "Checking"
    assert out[8]["content_block"] == {"type": "tool_use", "id": "call_1", "name": LONG_NAME, "input": {}}
    assert out[9]["delta"] == {"type": "input_json_delta", "partial_json": '{"q":"a"}'}
    assert out[11]["delta"]["stop_reason"] == "tool_use"
    assert out[11]["usage"] == {
        "input_tokens": 1500,
        "cache_read_input_tokens": 8000,
        "cache_creation_input_tokens": 500,
        "output_tokens": 50,
    }
    message = aggregate_message(projector.message_start(), out)
    assert [block["type"] for block in message["content"]] == ["thinking", "thinking", "tool_use"]
    assert message["content"][0] == {"type": "thinking", "thinking": "Plan\n\nMore", "signature": _signature()}
    assert message["content"][2]["input"] == {"q": "a"}
    assert message["stop_reason"] == "tool_use"


def _assert_sequential_blocks(out: list[dict]) -> None:
    """Every delta targets the open block, and blocks open and close one at a time in order."""
    open_index: int | None = None
    next_index = 0
    for event in out:
        if event["type"] == "content_block_start":
            assert open_index is None and event["index"] == next_index
            open_index = event["index"]
        elif event["type"] == "content_block_delta":
            assert event["index"] == open_index
        elif event["type"] == "content_block_stop":
            assert event["index"] == open_index
            open_index, next_index = None, next_index + 1
    assert open_index is None


def _call(item_id: str, name: str | None = None, arguments: str | None = None) -> dict:
    item: dict = {"id": item_id, "type": "function_call", "call_id": f"call_{item_id}"}
    if name is not None:
        item["name"] = name
    if arguments is not None:
        item["arguments"] = arguments
    return item


def _args(item_id: str, delta: str) -> dict:
    return {"type": "response.function_call_arguments.delta", "item_id": item_id, "delta": delta}


@pytest.mark.parametrize(
    "done_order",
    [("fc_a", "fc_b"), ("fc_b", "fc_a")],
    ids=["in_order", "second_finishes_first"],
)
def test_parallel_tool_calls_project_one_block_each(done_order: tuple[str, str]):
    projector = MessagesStreamProjector(model=MODEL, reported_model=MODEL, tool_names={}, envelope_key=KEY)
    final = {"fc_a": '{"path":"a"}', "fc_b": '{"path":"b"}'}
    names = {"fc_a": "Read", "fc_b": "Grep"}
    out = _feed(
        projector,
        [
            {"type": "response.output_item.added", "item": _call("fc_a", "Read")},
            {"type": "response.output_item.added", "item": _call("fc_b", "Grep")},
            _args("fc_a", '{"path":'),
            _args("fc_b", '{"path":'),
            _args("fc_b", '"b"}'),
            _args("fc_a", '"a"}'),
            *(
                {"type": "response.output_item.done", "item": _call(item_id, names[item_id], final[item_id])}
                for item_id in done_order
            ),
            {"type": "response.completed", "response": {"usage": {"input_tokens": 1, "output_tokens": 1}}},
        ],
    )
    _assert_sequential_blocks(out)
    message = aggregate_message(projector.message_start(), out)
    assert message["content"] == [
        {"type": "tool_use", "id": "call_fc_a", "name": "Read", "input": {"path": "a"}},
        {"type": "tool_use", "id": "call_fc_b", "name": "Grep", "input": {"path": "b"}},
    ]
    assert message["stop_reason"] == "tool_use"


def test_queued_tool_call_unfinished_at_completion_is_emitted_with_received_arguments():
    projector = MessagesStreamProjector(model=MODEL, reported_model=MODEL, tool_names={}, envelope_key=KEY)
    out = _feed(
        projector,
        [
            {"type": "response.output_item.added", "item": _call("fc_a", "Read")},
            {"type": "response.output_item.added", "item": _call("fc_b", "Grep")},
            _args("fc_b", '{"q":"x"}'),
            {"type": "response.output_item.done", "item": _call("fc_a", "Read", '{"path":"a"}')},
            {"type": "response.completed", "response": {"usage": {"input_tokens": 1, "output_tokens": 1}}},
        ],
    )
    _assert_sequential_blocks(out)
    message = aggregate_message(projector.message_start(), out)
    assert [block["input"] for block in message["content"]] == [{"path": "a"}, {"q": "x"}]


def test_text_web_search_and_incomplete_projection():
    projector = MessagesStreamProjector(model=MODEL, reported_model=MODEL, tool_names={}, envelope_key=KEY)
    out = _feed(
        projector,
        [
            {
                "type": "response.output_item.done",
                "item": {
                    "id": "ws_1",
                    "type": "web_search_call",
                    "action": {
                        "type": "search",
                        "query": "news",
                        "sources": [{"type": "url", "url": "https://a.test"}],
                    },
                },
            },
            {
                "type": "response.output_item.done",
                "item": {
                    "id": "msg_1",
                    "type": "message",
                    "phase": "final_answer",
                    "content": [{"type": "output_text", "text": "Answer"}],
                },
            },
            {"type": "response.incomplete", "response": {"incomplete_details": {"reason": "max_output_tokens"}}},
        ],
    )
    message = aggregate_message(projector.message_start(), out)
    assert message["content"] == [
        {"type": "server_tool_use", "id": "ws_1", "name": "web_search", "input": {"query": "news"}},
        {
            "type": "web_search_tool_result",
            "tool_use_id": "ws_1",
            "content": [
                {"type": "web_search_result", "title": "https://a.test", "url": "https://a.test", "page_age": None}
            ],
        },
        {"type": "text", "text": "Answer"},
    ]
    assert message["stop_reason"] == "max_tokens"


def _message(item_id: str, *parts: dict) -> dict:
    return {"type": "response.output_item.done", "item": {"id": item_id, "type": "message", "content": list(parts)}}


REFUSAL = {"type": "refusal", "refusal": "I can't help with that."}
REFUSAL_BLOCK = {"type": "text", "text": "I can't help with that."}


@pytest.mark.parametrize(
    ("events", "terminal", "content", "stop_reason"),
    [
        (
            [
                {"type": "response.refusal.delta", "item_id": "m", "delta": "I can't help with that."},
                _message("m", REFUSAL),
            ],
            {},
            [REFUSAL_BLOCK],
            "refusal",
        ),
        (
            [
                {"type": "response.output_text.delta", "item_id": "m", "delta": "Let me see."},
                _message("m", {"type": "output_text", "text": "Let me see."}, REFUSAL),
            ],
            {},
            [{"type": "text", "text": "Let me see."}, REFUSAL_BLOCK],
            "refusal",
        ),
        (
            [
                {"type": "response.output_item.added", "item": _call("fc_a", "Read")},
                _args("fc_a", '{"path":'),
                _message("m", REFUSAL),
                _args("fc_a", '"a"}'),
                {"type": "response.output_item.done", "item": _call("fc_a", "Read", '{"path":"a"}')},
            ],
            {},
            [{"type": "tool_use", "id": "call_fc_a", "name": "Read", "input": {"path": "a"}}, REFUSAL_BLOCK],
            "tool_use",
        ),
        (
            [_message("m", REFUSAL)],
            {"incomplete_details": {"reason": "max_output_tokens"}},
            [REFUSAL_BLOCK],
            "max_tokens",
        ),
        ([_message("m", {"type": "refusal", "refusal": ""})], {}, [], "end_turn"),
    ],
    ids=["only", "after_text", "during_tool_call", "incomplete", "empty"],
)
def test_refusal_projection(events: list[dict], terminal: dict, content: list[dict], stop_reason: str):
    projector = MessagesStreamProjector(model=MODEL, reported_model=MODEL, tool_names={}, envelope_key=KEY)
    kind = "response.incomplete" if terminal else "response.completed"
    out = _feed(projector, [*events, {"type": kind, "response": terminal}])
    _assert_sequential_blocks(out)
    message = aggregate_message(projector.message_start(), out)
    assert message["content"] == content
    assert message["stop_reason"] == stop_reason


def test_failures_before_and_after_output():
    overflow = {"code": "context_length_exceeded", "message": "Input exceeds the context window"}
    projector = MessagesStreamProjector(model=MODEL, reported_model=MODEL, tool_names={}, envelope_key=KEY)
    assert _feed(projector, [{"type": "response.failed", "response": {"error": overflow}}]) == []
    assert projector.failure == (
        400,
        {
            "type": "error",
            "error": {
                "type": "invalid_request_error",
                "message": "prompt is too long: Input exceeds the context window",
            },
        },
    )
    projector = MessagesStreamProjector(model=MODEL, reported_model=MODEL, tool_names={}, envelope_key=KEY)
    out = _feed(projector, [{"type": "response.output_text.delta", "item_id": "m", "delta": "Hi"}])
    out += projector.end_of_stream()
    assert projector.failure is None
    assert [event["type"] for event in out] == [
        "content_block_start",
        "content_block_delta",
        "content_block_stop",
        "error",
    ]


@pytest.mark.parametrize(
    ("status", "error", "expected"),
    [
        (429, {"code": "usage_limit_reached", "message": "limit"}, (429, "rate_limit_error")),
        (
            400,
            {"code": "subscription_sharing_usage_limit_exceeded", "type": "invalid_request_error", "message": "limit"},
            (429, "rate_limit_error"),
        ),
        (502, {"code": "server_is_overloaded", "message": "busy"}, (529, "overloaded_error")),
        (401, {"message": "bad"}, (401, "authentication_error")),
        (403, {"type": "permission_error", "message": "no"}, (403, "permission_error")),
        (400, {"code": "invalid_value", "message": "bad"}, (400, "invalid_request_error")),
        (503, {"code": "no_accounts", "message": "none"}, (503, "api_error")),
    ],
)
def test_error_mapping(status, error, expected):
    mapped_status, envelope = anthropic_error(status, error)
    assert (mapped_status, envelope["error"]["type"]) == expected


def test_token_estimate_bounds_attachments():
    image = "data:image/png;base64," + "A" * 2_000_000
    payload = {"instructions": "x" * 400, "input": [{"type": "input_image", "image_url": image}], "tools": []}
    assert estimate_input_tokens(payload) < 5_000


@pytest.mark.parametrize(
    ("model", "alias"),
    [
        ("gpt-6.1-sol", "clb-claude-gpt-6.1-sol"),
        ("openrouter/z-ai/glm-5.3-flash", "clb-claude-openrouter~sz-ai~sglm-5.3-flash"),
        ("lab/a~s", "clb-claude-lab~sa~ts"),
    ],
)
def test_discovery_alias_round_trip(model, alias):
    assert discovery_alias(model) == alias
    assert decode_discovery_alias(alias) == ModelSelection(model)
    assert "claude" in alias and not alias.startswith("claude-")
    fast_alias = discovery_alias(model, fast=True)
    assert fast_alias == alias + "~fast"
    assert decode_discovery_alias(fast_alias) == ModelSelection(model, fast=True)


def test_discovery_alias_leaves_model_names_and_rejects_invalid_aliases():
    assert decode_discovery_alias("claude-opus-5-5") == ModelSelection("claude-opus-5-5")
    assert decode_discovery_alias("gpt-6.1-sol") == ModelSelection("gpt-6.1-sol")
    # An escaped tilde before "fast" belongs to the model name, not the Fast marker.
    assert decode_discovery_alias("clb-claude-lab~tfast") == ModelSelection("lab~fast")
    for invalid in (
        "clb-claude-",
        "clb-claude-gpt~x",
        "clb-claude-gpt~",
        "clb-claude-~fast",
        "clb-claude-gpt~fast~fast",
    ):
        with pytest.raises(MessagesRequestError):
            decode_discovery_alias(invalid)


def test_fast_selector_requests_priority_tier():
    assert "service_tier" not in _translate({"messages": [{"role": "user", "content": "Hi"}]}).payload
    fast = _translate({"messages": [{"role": "user", "content": "Hi"}]}, fast=True)
    assert fast.payload["service_tier"] == "priority"


def test_projection_reports_requested_model_and_seals_routed_model():
    alias = discovery_alias(MODEL)
    projector = MessagesStreamProjector(model=MODEL, reported_model=alias, tool_names={}, envelope_key=KEY)
    out = _feed(
        projector,
        [
            {
                "type": "response.output_item.done",
                "item": {"id": "rs_1", "type": "reasoning", "summary": [], "encrypted_content": "enc-1"},
            },
            {"type": "response.completed", "response": {"usage": {"input_tokens": 1, "output_tokens": 1}}},
        ],
    )
    message = aggregate_message(projector.message_start(), out)
    assert message["model"] == alias
    assert message["content"][0]["signature"] == _signature()
