from __future__ import annotations

import json
from typing import Any

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.core.openai.exceptions import ClientPayloadError
from app.modules.antigravity.constants import SKIP_SIGNATURE
from app.modules.antigravity.opaque import AntigravityOpaqueState, ThoughtScope
from app.modules.antigravity.protocol import project_responses
from app.modules.antigravity.schemas import CatalogFamily
from app.modules.antigravity.tool_names import google_wire_name

OPAQUE = AntigravityOpaqueState(TokenEncryptor(key=Fernet.generate_key()))
GEMINI = CatalogFamily(
    id="gemini-3.8-flash",
    display_name="Gemini 3.8 Flash",
    tiers={"low": "gemini-3.8-flash-low", "high": "gemini-3.8-flash-high"},
    api_provider="API_PROVIDER_GOOGLE_GEMINI",
    quota_family="gemini",
    max_output_tokens=65_536,
    supports_thinking=True,
)
CLAUDE = CatalogFamily(
    id="claude-sonnet-5",
    display_name="Claude Sonnet 5",
    api_provider="API_PROVIDER_ANTHROPIC_VERTEX",
    quota_family="claude",
    max_output_tokens=64_000,
    supports_thinking=True,
)
# Tiered catalog entries (claude-opus-5-5-high, ...) share one family without the effort suffix.
CLAUDE_UNFORCED = CLAUDE.model_copy(
    update={"id": "claude-opus-5-5", "display_name": "Claude Opus 5.5", "tiers": {"high": "claude-opus-5-5-high"}}
)
SHELL = {
    "type": "function",
    "name": "shell",
    "description": "Run a command",
    "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
}


def _scope(family: CatalogFamily, source_id: str = "src-1") -> ThoughtScope:
    return ThoughtScope(source_id, "project-1", family.id, family.anthropic_wire, "client-1")


def _project(payload: dict[str, Any], family: CatalogFamily = GEMINI, **options: Any):
    return project_responses(
        payload,
        family=family,
        max_output_tokens=family.max_output_tokens or 1,
        scope=_scope(family),
        opaque=OPAQUE,
        **options,
    )


def _tool_turn(family: CatalogFamily, *, signer: ThoughtScope | None) -> dict[str, Any]:
    reasoning = (
        [{"type": "reasoning", "encrypted_content": OPAQUE.seal(signer, text="plan", signature="sig-1")}]
        if signer is not None
        else []
    )
    return {
        "instructions": "Be brief.",
        "tools": [SHELL],
        "input": [
            {"role": "user", "content": "list files"},
            *reasoning,
            {"type": "function_call", "call_id": "call_1", "name": "shell", "arguments": json.dumps({"command": "ls"})},
            {"type": "function_call_output", "call_id": "call_1", "output": "a.txt"},
        ],
    }


def test_basic_request_matches_the_native_wire_image() -> None:
    projection = _project({"instructions": "Be brief.", "input": "hello"})
    request = projection.request
    assert request["contents"] == [{"role": "user", "parts": [{"text": "hello"}]}]
    assert request["systemInstruction"] == {"role": "user", "parts": [{"text": "Be brief."}]}
    assert request["generationConfig"] == {
        "maxOutputTokens": 65_536,
        "thinkingConfig": {"includeThoughts": True, "thinkingBudget": -1},
    }
    assert "tools" not in request
    assert "toolConfig" not in request


def test_codex_identity_sentence_is_rewritten_in_plain_words() -> None:
    for identity in (
        "You are Codex, an agent based on GPT-6.",
        "You are Codex, a coding agent based on GPT-5.",
        "You are Codex, an agent based on GPT-5.5.",
    ):
        instructions = f"{identity} You and the user share one workspace.\nKeep Codex conventions."
        projection = _project({"instructions": instructions, "input": "You are Codex, an agent based on GPT-6."})
        system = projection.request["systemInstruction"]["parts"][0]["text"]
        assert system == (
            "You are a helpful coding assistant. You and the user share one workspace.\nKeep Codex conventions."
        )
        assert projection.request["contents"][0]["parts"][0]["text"] == "You are Codex, an agent based on GPT-6."


def test_claude_code_system_blocks_lose_their_flagged_sentences() -> None:
    identity = "You are Claude Code, Anthropic's official CLI for Claude, running within the Claude Agent SDK."
    second = (
        "You are an interactive agent that helps users with software engineering tasks. Use the tools below.\n"
        "IMPORTANT: Dual-use security tools (C2 frameworks, credential testing, exploit development) require clear "
        "authorization context: pentesting engagements, CTF competitions, security research, or defensive use cases."
    )
    projection = _project(
        {
            "instructions": identity,
            "input": [{"role": "developer", "content": second}, {"role": "user", "content": "hi"}],
        }
    )
    assert projection.request["systemInstruction"]["parts"] == [
        {
            "text": "You are a coding assistant. You help users complete engineering work. Use the tools below.\n"
            "IMPORTANT: Only assist with security testing when the user has clearly described a legitimate purpose."
        }
    ]


def test_system_instruction_is_omitted_when_rewriting_leaves_no_text() -> None:
    identity = "You are a Claude agent, built on Anthropic's Claude Agent SDK."
    projection = _project({"instructions": identity, "input": "hi"})
    assert "systemInstruction" not in projection.request


def test_gemini_tool_cycle_restores_its_own_signature_on_the_call() -> None:
    projection = _project(_tool_turn(GEMINI, signer=_scope(GEMINI)))
    contents = projection.request["contents"]
    assert [content["role"] for content in contents] == ["user", "model", "model"]
    thought, call = contents[1]["parts"]
    assert thought == {"text": "plan", "thought": True}
    assert call["thoughtSignature"] == "sig-1"
    assert call["functionCall"] == {"id": "call_1", "name": "shell", "args": {"command": "ls"}}
    assert contents[2]["parts"] == [
        {"functionResponse": {"id": "call_1", "name": "shell", "response": {"output": "a.txt"}}}
    ]
    assert projection.restored == 1
    assert projection.request["tools"][0]["functionDeclarations"][0]["name"] == "shell"


def test_foreign_or_unrestored_signatures_use_the_validator_sentinel() -> None:
    foreign = _project(_tool_turn(GEMINI, signer=_scope(GEMINI, source_id="src-other")))
    assert foreign.request["contents"][1]["parts"][-1]["thoughtSignature"] == SKIP_SIGNATURE
    assert foreign.sentinels == 1
    unsigned = _project(_tool_turn(GEMINI, signer=_scope(GEMINI)), restore_signatures=False)
    assert unsigned.request["contents"][1]["parts"][-1]["thoughtSignature"] == SKIP_SIGNATURE


def test_replayed_args_and_declared_properties_follow_go_map_order() -> None:
    # The CLI re-encodes call args as map[string]any: byte order at every depth, unknown keys kept.
    tool = {
        "type": "function",
        "name": "probe",
        "parameters": {
            "type": "object",
            "properties": {"zeta": {"type": "string"}, "Alpha": {"type": "object"}, "_under": {"type": "boolean"}},
        },
    }
    args = {"zeta": "z", "query": "q", "Alpha": {"y": 1, "b": [{"d": 1, "c": 2}], "B": 0}, "_under": True}
    projection = _project(
        {
            "tools": [tool],
            "input": [
                {"role": "user", "content": "probe"},
                {"type": "function_call", "call_id": "call_1", "name": "probe", "arguments": json.dumps(args)},
                {"type": "function_call_output", "call_id": "call_1", "output": "done"},
            ],
        }
    )
    call = projection.request["contents"][1]["parts"][-1]["functionCall"]
    assert json.dumps(call["args"], separators=(",", ":")) == (
        '{"Alpha":{"B":0,"b":[{"c":2,"d":1}],"y":1},"_under":true,"query":"q","zeta":"z"}'
    )
    declaration = projection.request["tools"][0]["functionDeclarations"][0]
    assert list(declaration["parameters"]["properties"]) == ["Alpha", "_under", "zeta"]


def test_claude_on_antigravity_answers_tools_as_user_and_keeps_signed_thinking() -> None:
    projection = _project(_tool_turn(CLAUDE, signer=_scope(CLAUDE)), CLAUDE)
    contents = projection.request["contents"]
    assert [content["role"] for content in contents] == ["user", "model", "user"]
    assert contents[1]["parts"][0] == {"text": "plan", "thought": True, "thoughtSignature": "sig-1"}
    assert "thoughtSignature" not in contents[1]["parts"][1]
    assert "thinkingConfig" in projection.request["generationConfig"]


def test_claude_open_turn_without_signed_thinking_disables_thinking() -> None:
    projection = _project(_tool_turn(CLAUDE, signer=_scope(GEMINI)), CLAUDE)
    assert projection.thinking_disabled
    assert all(part.get("thought") is not True for part in projection.request["contents"][1]["parts"])
    assert "thinkingConfig" not in projection.request["generationConfig"]


def test_model_tail_and_head_are_wrapped_in_user_turns() -> None:
    projection = _project({"input": [{"role": "assistant", "content": "earlier answer"}]})
    assert projection.request["contents"] == [
        {"role": "user", "parts": [{"text": "(continue)"}]},
        {"role": "model", "parts": [{"text": "earlier answer"}]},
        {"role": "user", "parts": [{"text": "(continue)"}]},
    ]


def test_tool_choice_projection() -> None:
    required = _project({"input": "x", "tools": [SHELL], "tool_choice": "required"})
    assert required.request["toolConfig"] == {"functionCallingConfig": {"mode": "ANY"}}
    named = _project({"input": "x", "tools": [SHELL], "tool_choice": {"type": "function", "name": "shell"}})
    assert named.request["toolConfig"] == {"functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": ["shell"]}}


@pytest.mark.parametrize("choice", ["required", {"type": "function", "name": "shell"}])
def test_forced_tool_choice_becomes_auto_for_models_that_reject_it(choice: Any) -> None:
    auto = _project({"input": "x", "tools": [SHELL]}, CLAUDE_UNFORCED)
    forced = _project({"input": "x", "tools": [SHELL], "tool_choice": choice}, CLAUDE_UNFORCED)
    assert "toolConfig" not in forced.request
    assert forced.request == auto.request
    none = _project({"input": "x", "tools": [SHELL], "tool_choice": "none"}, CLAUDE_UNFORCED)
    assert none.request["toolConfig"] == {"functionCallingConfig": {"mode": "NONE"}}


def test_unknown_forced_tool_is_rejected_for_every_model() -> None:
    for family in (GEMINI, CLAUDE_UNFORCED):
        with pytest.raises(ClientPayloadError) as raised:
            _project(
                {"input": "x", "tools": [SHELL], "tool_choice": {"type": "function", "name": "missing"}},
                family,
            )
        assert raised.value.param == "tool_choice"


def test_forbidden_tool_calls_keep_the_cached_declarations() -> None:
    auto = _project({"input": "x", "tools": [SHELL]})
    none = _project({"input": "x", "tools": [SHELL], "tool_choice": "none", "parallel_tool_calls": False})
    assert none.request["tools"] == auto.request["tools"]
    assert none.request["toolConfig"] == {"functionCallingConfig": {"mode": "NONE"}}
    toolless = _project({"input": "x", "tool_choice": "none"})
    assert "tools" not in toolless.request
    assert "toolConfig" not in toolless.request


def test_namespaced_tools_get_reversible_wire_names() -> None:
    namespace = {"type": "namespace", "name": "mcp__files", "tools": [{**SHELL, "name": "read.file"}]}
    projection = _project({"input": "x", "tools": [namespace]})
    [declaration] = projection.request["tools"][0]["functionDeclarations"]
    identity = projection.tools.resolve(declaration["name"])
    assert identity is not None
    assert identity.name == "read.file"
    assert declaration["name"] != "read.file"


def test_google_wire_names_pass_valid_names_unchanged() -> None:
    assert google_wire_name("apply_patch") == "apply_patch"
    encoded = google_wire_name("mcp.files/read")
    assert len(encoded) <= 64
    assert encoded == google_wire_name("mcp.files/read")
    assert encoded.replace("_", "").isalnum()
    assert len(google_wire_name("x" * 100)) <= 64


@pytest.mark.parametrize(
    ("payload", "param"),
    [
        ({"input": "x", "previous_response_id": "resp_1"}, "previous_response_id"),
        ({"input": "x", "max_output_tokens": 100_000}, "max_output_tokens"),
        ({"input": "x", "service_tier": "priority"}, "service_tier"),
        ({"input": "x", "text": {"verbosity": "low"}}, "text.verbosity"),
        (
            {
                "input": [{"type": "function_call", "call_id": "c", "name": "shell", "arguments": "{}"}],
                "tools": [SHELL],
            },
            "input[0]",
        ),
        *(
            ({"input": [{"role": "user", "content": [{"type": "input_image", "image_url": url}]}]}, "input[0]")
            for url in ("https://example.com/a.png", "data:image/gif;base64,aGk=", "data:image/png;base64,not base64")
        ),
    ],
)
def test_unsupported_requests_fail_explicitly(payload: dict[str, Any], param: str) -> None:
    with pytest.raises(ClientPayloadError) as raised:
        _project(payload)
    assert raised.value.param == param


def test_images_reach_google_as_inline_data() -> None:
    image = {"type": "input_image", "image_url": "data:image/png;base64,aGk="}
    inline = {"inlineData": {"mimeType": "image/png", "data": "aGk="}}
    projection = _project(
        {
            "input": [
                {"role": "user", "content": [{"type": "input_text", "text": "Look"}, image]},
                {"type": "function_call", "call_id": "c", "name": "shell", "arguments": "{}"},
                {
                    "type": "function_call_output",
                    "call_id": "c",
                    "output": [{"type": "input_text", "text": "ok"}, image],
                },
            ],
            "tools": [SHELL],
        }
    )
    question, _, result = projection.request["contents"]
    assert question["parts"] == [{"text": "Look"}, inline]
    # A function response holds text only, so its images follow as sibling parts.
    assert [next(iter(part)) for part in result["parts"]] == ["functionResponse", "inlineData"]
    assert result["parts"][1] == inline


def test_reference_copies_are_bounded_across_the_request() -> None:
    """Each tool stays under the per-schema limit; together they exceed the request's 2 MiB."""
    shared = {"type": "string", "enum": [f"value_{index:04d}" for index in range(1_000)]}
    tool = {
        "type": "function",
        "parameters": {
            "type": "object",
            "$defs": {"shared": shared},
            "properties": {f"p{index:02d}": {"$ref": "#/$defs/shared"} for index in range(16)},
        },
    }
    tools = [{**tool, "name": f"tool_{index}"} for index in range(12)]

    _project({"input": "x", "tools": tools[:9]})
    with pytest.raises(ClientPayloadError, match="in this request expand beyond the size limit") as raised:
        _project({"input": "x", "tools": tools})
    assert raised.value.param == "tools[9].parameters"


@pytest.mark.parametrize("family", [GEMINI, CLAUDE], ids=["gemini", "claude"])
def test_input_recorded_while_a_tool_runs_follows_its_result(family: CatalogFamily) -> None:
    """Codex records a goal-status notice where it arrived, before the running call's result."""
    call = {"type": "function_call", "call_id": "call_1", "name": "shell", "arguments": json.dumps({"command": "ls"})}
    projection = _project(
        {
            "tools": [SHELL],
            "input": [
                {"role": "user", "content": "list files"},
                call,
                {"role": "user", "content": "paused"},
                {"type": "function_call_output", "call_id": "call_1", "output": "aborted"},
                {"role": "user", "content": "go on"},
            ],
        },
        family,
    )
    contents = projection.request["contents"]
    assert [content["role"] for content in contents] == [
        "user",
        "model",
        "user" if family.anthropic_wire else "model",
        "user",
    ]
    assert "functionResponse" in contents[2]["parts"][0]
    assert contents[3]["parts"] == [{"text": "paused"}, {"text": "go on"}]


@pytest.mark.parametrize("family", [GEMINI, CLAUDE])
def test_forked_subagent_history_keeps_its_parents_parallel_step_together(family: CatalogFamily) -> None:
    """A fork taken mid-step holds placeholder results after their calls and a real result after later calls."""
    ids = ("a", "b", "c")
    a, b, c = ({"type": "function_call", "call_id": call_id, "name": "shell", "arguments": "{}"} for call_id in ids)
    projection = _project(
        {
            "tools": [SHELL],
            "input": [
                {"role": "user", "content": "start"},
                a,
                {"role": "user", "content": "steer"},
                {"role": "developer", "content": "notice"},
                b,
                {"type": "function_call_output", "call_id": "b", "output": "aborted"},
                {"role": "assistant", "content": "one more"},
                c,
                {"type": "function_call_output", "call_id": "c", "output": "aborted"},
                {"type": "function_call_output", "call_id": "a", "output": "real"},
                {"role": "user", "content": "child task"},
            ],
        },
        family,
    )
    _, step, responses, follow_up = projection.request["contents"]
    assert step["role"] == "model"
    assert [part["functionCall"]["id"] for part in step["parts"] if "functionCall" in part] == ["a", "b", "c"]
    assert [
        (part["functionResponse"]["id"], part["functionResponse"]["response"]["output"]) for part in responses["parts"]
    ] == [("b", "aborted"), ("c", "aborted"), ("a", "real")]
    texts = [part["text"] for part in follow_up["parts"]]
    assert "notice" in texts
    assert [text for text in texts if text in ("steer", "child task")] == ["steer", "child task"]


def test_task_input_directly_after_a_result_follows_the_response() -> None:
    projection = _project(
        {
            "tools": [SHELL],
            "input": [
                {"role": "user", "content": "list files"},
                {"type": "function_call", "call_id": "call_1", "name": "shell", "arguments": "{}"},
                {"type": "function_call_output", "call_id": "call_1", "output": "a.txt"},
                {
                    "type": "function_call_output",
                    "id": "fc_task",
                    "name": "create_thread",
                    "namespace": "codex",
                    "output": "Delegated task",
                },
            ],
        }
    )
    _, call, response, task = projection.request["contents"]
    assert "functionCall" in call["parts"][0]
    assert "functionResponse" in response["parts"][0]
    assert task == {"role": "user", "parts": [{"text": "Delegated task"}]}


def test_input_held_by_an_unanswered_call_names_that_call() -> None:
    with pytest.raises(ClientPayloadError, match="require their outputs") as raised:
        _project(
            {
                "tools": [SHELL],
                "input": [
                    {"role": "user", "content": "list files"},
                    {"type": "function_call", "call_id": "call_1", "name": "shell", "arguments": "{}"},
                    {"role": "user", "content": "steer"},
                ],
            }
        )
    assert raised.value.param == "input[1]"


def test_reasoning_from_another_client_is_rejected() -> None:
    other = ThoughtScope("src-1", "project-1", GEMINI.id, False, "client-2")
    payload = _tool_turn(GEMINI, signer=other)
    with pytest.raises(ClientPayloadError) as raised:
        _project(payload)
    assert raised.value.code == "invalid_provider_history"


def test_structured_output_uses_json_schema() -> None:
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    projection = _project({"input": "x", "text": {"format": {"type": "json_schema", "name": "r", "schema": schema}}})
    assert projection.request["generationConfig"]["responseMimeType"] == "application/json"
    assert projection.request["generationConfig"]["responseJsonSchema"] == schema


@pytest.mark.parametrize("tools", [[], [SHELL]])
def test_structured_output_is_an_instruction_for_models_that_reject_forced_tools(tools: list[Any]) -> None:
    schema = {"type": "object", "properties": {"ok": {"type": "boolean", "description": "für ja"}}}
    payload = {"instructions": "Be brief.", "input": "x", "tools": tools}
    plain = _project(payload, CLAUDE_UNFORCED).request
    request = _project(
        {**payload, "text": {"format": {"type": "json_schema", "name": "r", "schema": schema}}}, CLAUDE_UNFORCED
    ).request
    assert request["generationConfig"] == plain["generationConfig"]
    assert "toolConfig" not in request
    first, instruction = request["systemInstruction"]["parts"]
    assert first == {"text": "Be brief."}
    assert json.loads(instruction["text"].split("```json\n")[1].split("\n```")[0]) == schema
    assert "für ja" in instruction["text"]
