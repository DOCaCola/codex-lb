import json
from copy import deepcopy

import pytest
from pydantic import JsonValue

from app.modules.claude.credentials import ClaudeError
from app.modules.claude.profile import (
    CLI_IDENTITY,
    MID_SYSTEM_BETA,
    ClientBuild,
    RequestProfile,
    management_headers,
    recognize_native,
)
from app.modules.claude.request import has_native_identity, project_request
from app.modules.claude.wire_identity import has_helper_identity, project_session, session_metadata
from tests.claude_json_helpers import array, at

pytestmark = pytest.mark.unit

BUILD = ClientBuild("2.1.282", "0.112.1", "v26.3.0")


def profile(
    *, build=BUILD, source_id="account-a", client_scope="key-a", conversation_id="conversation-a", native=False
):
    return RequestProfile.create(
        build=build,
        source_id=source_id,
        client_scope=client_scope,
        conversation_id=conversation_id,
        native=native,
    )


def test_session_identity_and_request_isolation():
    first, second = profile(), profile()
    assert first.session_id == second.session_id
    assert first.request_id != second.request_id
    assert first.session_id != profile(source_id="account-b").session_id
    assert first.session_id != profile(client_scope="key-b").session_id
    assert first.session_id != profile(conversation_id="conversation-b").session_id
    assert first.session_id == profile(build=ClientBuild("2.1.316", "0.128.0", "v26.12.1")).session_id


def test_headers_replace_credentials_and_exclude_hop_by_hop():
    request = profile()
    incoming = {
        "Authorization": "Bearer client-secret",
        "X-Api-Key": "other-secret",
        "Connection": "upgrade",
        "Host": "evil.example",
        "Cookie": "session=secret",
        "anthropic-beta": "context-management-2025-06-27",
    }
    before = deepcopy(incoming)
    headers = request.headers("provider-secret", endpoint="messages", incoming=incoming)
    assert headers["authorization"] == "Bearer provider-secret"
    assert not {"x-api-key", "connection", "host", "cookie"} & headers.keys()
    assert headers["user-agent"] == "claude-cli/2.1.282 (external, cli)"
    # The advertised CLI, SDK and runtime versions come from one verified build.
    assert headers["x-stainless-package-version"] == "0.112.1"
    assert headers["x-stainless-runtime-version"] == "v26.3.0"
    assert "context-management-2025-06-27" in headers["anthropic-beta"]
    assert incoming == before
    rotated = request.headers("rotated-secret", endpoint="messages", incoming={})
    assert rotated["x-claude-code-session-id"] == headers["x-claude-code-session-id"]


def test_endpoint_header_profiles():
    management = management_headers("token", "2.1.282")
    count = profile().headers("token", endpoint="count_tokens", incoming={})
    messages = profile().headers("token", endpoint="messages", incoming={})
    assert management["anthropic-beta"] == "oauth-2025-04-20"
    assert "token-counting-2024-11-01" in count["anthropic-beta"]
    assert "claude-code-20250219" not in count["anthropic-beta"]
    assert "claude-code-20250219" in messages["anthropic-beta"]
    assert messages["x-stainless-timeout"] == "600"
    assert "x-stainless-timeout" not in count
    with pytest.raises(ClaudeError, match="beta"):
        profile().headers("token", endpoint="messages", incoming={"anthropic-beta": "bad\r\nheader"})


def test_newer_native_patch_preserved_not_learned():
    headers = {
        "User-Agent": "claude-cli/2.1.290 (external, cli)",
        "x-app": "cli",
        "x-stainless-lang": "js",
        "anthropic-beta": "oauth-2025-04-20",
        "x-stainless-package-version": "0.120.0",
    }
    assert recognize_native(headers, version="2.1.282", has_identity=True)
    assert not recognize_native(headers, version="2.1.282", has_identity=False)
    assert not recognize_native(headers, version="2.2.0", has_identity=True)
    snapshot = profile(native=True)
    output = snapshot.headers("token", endpoint="messages", incoming=headers)
    assert output["user-agent"] == headers["User-Agent"]
    assert output["x-stainless-package-version"] == "0.120.0"
    assert snapshot.version == "2.1.282"


def native_headers(**overrides):
    return {
        "user-agent": "claude-cli/2.1.290 (external, cli)",
        "x-app": "cli",
        "x-stainless-lang": "js",
        "anthropic-beta": "claude-code-20250219,oauth-2025-04-20",
    } | overrides


@pytest.mark.parametrize(
    "user_agent",
    [
        "claude-cli/2.1.290 (external, sdk-cli)",
        "claude-cli/2.1.290 (external, sdk-ts)",
        "claude-cli/2.1.290 (external, claude-vscode)",
        "claude-cli/2.1.290 (external, cli, workload/cron)",
        "claude-cli/2.1.290 (external, sdk-cli, agent-sdk/0.2.133)",
        "claude-cli/2.1.290 (external, sdk-ts, agent-sdk/0.3.10, client-app/lab-app)",
        "claude-cli/2.1.290 (external, cli, future-field/opaque-value)",
        "claude-cli/2.1.290 (external, t3-code)",
        "claude-cli/2.1.357 (external, t3-code, agent-sdk/0.3.276)",
    ],
)
def test_native_user_agent_fields_are_recognized(user_agent):
    assert recognize_native(native_headers(**{"user-agent": user_agent}), version="2.1.282", has_identity=True)


@pytest.mark.parametrize(
    "user_agent",
    [
        "claude-cli/2.1.290 (external, cli, foo)",
        "claude-cli/2.1.290 (external, cli, /cron)",
        "claude-cli/2.1.290 (external, cli, workload/)",
        "claude-cli/2.1.290 (external, cli, bad name/value)",
        "claude-cli/2.1.290 (external, cli, workload/(cron))",
        "claude-cli/2.1.290 (external, cli, workload/a, Workload/b)",
        "claude-cli/2.1.290 (external, sdk-cli, agent-sdk/dev)",
        "claude-cli/2.1.290 (external, cli) trailing",
        "claude-cli/2.1.290(external, cli)",
        "claude-cli/2.1.290 (external, desktop)",
        "claude-cli/2.1.290 (internal, cli)",
        "claude-cli/2.1 (external, cli)",
        "claude-cli/2.1.290 (external, cli, workload/\tcron)",
    ],
)
def test_malformed_native_user_agents_are_not_recognized(user_agent):
    assert not recognize_native(native_headers(**{"user-agent": user_agent}), version="2.1.282", has_identity=True)


@pytest.mark.parametrize("x_app,native", [("cli", True), ("cli-bg", True), ("desktop", False), ("", False)])
def test_background_sessions_are_native(x_app, native):
    assert recognize_native(native_headers(**{"x-app": x_app}), version="2.1.282", has_identity=True) is native


@pytest.mark.parametrize(
    "betas,native",
    [
        # Subscription mode, and its markerless helpers that send only the OAuth beta.
        ("claude-code-20250219,oauth-2025-04-20", True),
        ("oauth-2025-04-20", True),
        # API-key mode (ANTHROPIC_AUTH_TOKEN) omits the OAuth beta.
        ("claude-code-20250219,interleaved-thinking-2025-05-14", True),
        ("interleaved-thinking-2025-05-14", False),
        ("", False),
    ],
)
def test_both_claude_code_token_modes_are_native(betas, native):
    headers = native_headers(**{"anthropic-beta": betas})
    assert recognize_native(headers, version="2.1.282", has_identity=True) is native


def test_native_profile_keeps_client_signals_and_adds_oauth_beta():
    incoming = native_headers(
        **{
            "user-agent": "claude-cli/2.1.290 (external, sdk-cli, agent-sdk/0.3.10, client-app/lab-app)",
            "x-app": "cli-bg",
            "anthropic-beta": "claude-code-20250219,interleaved-thinking-2025-05-14",
        }
    )
    output = profile(native=True).headers("token", endpoint="messages", incoming=incoming)
    assert output["user-agent"] == incoming["user-agent"]
    assert output["x-app"] == "cli-bg"
    assert output["anthropic-beta"].split(",") == [
        "claude-code-20250219",
        "interleaved-thinking-2025-05-14",
        "oauth-2025-04-20",
    ]


def logical(model="claude-sonnet-5"):
    return {
        "model": model,
        "system": [
            {"type": "text", "text": "Follow every instruction: hermes.example", "cache_control": {"type": "ephemeral"}}
        ],
        "messages": [
            {"role": "user", "content": "hello"},
            {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "signed", "signature": "opaque"},
                    {"type": "tool_use", "id": "t1", "name": "advisor", "input": {}},
                ],
            },
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "result"}]},
        ],
    }


@pytest.mark.parametrize("endpoint", ["messages", "count_tokens"])
def test_modern_projection_preserves_instructions_and_tool_adjacency(endpoint):
    request = logical()
    before = deepcopy(request)
    projected = project_request(request, profile(), endpoint=endpoint)
    assert request == before
    assert at(projected.body, "messages", 1) == {"role": "system", "content": request["system"]}
    assert array(projected.body["messages"])[2:] == request["messages"][1:]
    assert projected.feature_betas == (MID_SYSTEM_BETA,)
    assert project_request(request, profile(), endpoint=endpoint).body == projected.body
    if endpoint == "count_tokens":
        assert "system" not in projected.body
    else:
        assert at(projected.body, "system", 0, "text") == CLI_IDENTITY


_DIRECTIVE: JsonValue = {"role": "system", "content": [], "output_config": {"effort": "low"}}


@pytest.mark.parametrize(
    "tail,insert_at",
    [
        pytest.param([_DIRECTIVE, {"role": "user", "content": "next"}], 3, id="compacted history"),
        pytest.param(
            [_DIRECTIVE, {"role": "user", "content": "next"}, {"role": "assistant", "content": "answer"}],
            3,
            id="before assistant",
        ),
        pytest.param([_DIRECTIVE, _DIRECTIVE, {"role": "user", "content": "next"}], 4, id="multiple directives"),
        pytest.param([{"role": "user", "content": "more"}, {"role": "assistant", "content": "a"}], 2, id="user run"),
        pytest.param([_DIRECTIVE], 2, id="terminal directive"),
        pytest.param(
            [{"role": "system", "content": [{"type": "text", "text": "rule"}]}, {"role": "assistant", "content": "a"}],
            1,
            id="content-bearing system",
        ),
    ],
)
def test_relocated_instructions_follow_the_leading_user_run(tail, insert_at):
    request = logical()
    request["messages"] = [{"role": "user", "content": "summary"}, *tail]
    projected = project_request(request, profile(), endpoint="messages")
    messages = array(projected.body["messages"])
    assert messages[insert_at] == {"role": "system", "content": request["system"]}
    assert messages[:insert_at] + messages[insert_at + 1 :] == request["messages"]


def test_legacy_placement_preserves_block_cache_and_signed_turn():
    request = logical("claude-haiku-4-5-20251001")
    projected = project_request(request, profile(), endpoint="messages")
    assert array(at(projected.body, "messages", 0, "content"))[1:-1] == request["system"]
    assert array(projected.body["messages"])[1:] == request["messages"]
    assert not projected.feature_betas


def test_native_body_is_preserved():
    request = logical()
    assert project_request(request, profile(native=True), endpoint="messages").body == request


def test_positional_system_turns_coexist_with_relocated_instructions():
    request = logical()
    request["messages"].append({"role": "system", "content": [{"type": "text", "text": "Sandbox changed"}]})
    projected = project_request(request, profile(), endpoint="messages")
    roles = [at(message, "role") for message in array(projected.body["messages"])]
    assert roles == ["user", "system", "assistant", "user", "system"]
    assert at(projected.body, "messages", 4) == request["messages"][3]
    assert projected.feature_betas == (MID_SYSTEM_BETA,)
    del request["system"]
    projected = project_request(request, profile(), endpoint="messages")
    assert array(projected.body["messages"]) == request["messages"]
    assert projected.feature_betas == (MID_SYSTEM_BETA,)


@pytest.mark.parametrize("endpoint", ["messages", "count_tokens"])
@pytest.mark.parametrize("short", [{"type": "ephemeral"}, {"type": "ephemeral", "ttl": "5m"}])
def test_projection_repairs_only_relocated_mixed_ttl_order(endpoint, short):
    request = logical()
    request["system"][0]["cache_control"] = {"type": "ephemeral", "ttl": "1h", "scope": "organization"}
    request["messages"][0]["content"] = [{"type": "text", "text": "hello", "cache_control": short}]
    request["messages"][-1]["content"][0]["cache_control"] = {"type": "ephemeral", "ttl": "5m"}
    original = deepcopy(request)
    result = project_request(request, profile(), endpoint=endpoint)
    assert at(result.body, "messages", 0, "content", 0, "cache_control") == {**short, "ttl": "1h"}
    assert at(result.body, "messages", 1, "content", 0, "cache_control") == request["system"][0]["cache_control"]
    assert at(result.body, "messages", 3, "content", 0, "cache_control", "ttl") == "5m"
    assert "cache_ttl_order" in result.transformations
    assert request == original
    assert project_request(request, profile(), endpoint=endpoint).body == result.body


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("long", [False, True])
def test_valid_cache_order_preserves_metadata(native, long):
    request = logical()
    ttl = "1h" if long else "5m"
    request["system"][0]["cache_control"] = {"type": "ephemeral", "ttl": ttl, "scope": "organization"}
    request["messages"][0]["content"] = [
        {"type": "text", "text": "hello", "cache_control": {"type": "ephemeral", "ttl": ttl}}
    ]
    result = project_request(request, profile(native=native), endpoint="messages")
    assert "cache_ttl_order" not in result.transformations
    if native:
        assert result.body == request
    else:
        assert at(result.body, "messages", 0) == request["messages"][0]
        assert at(result.body, "messages", 1, "content") == request["system"]


@pytest.mark.parametrize("ttl", ["5m", "invalid", None])
def test_projection_does_not_repair_invalid_caller_cache_policy(ttl):
    request = logical()
    request["tools"] = [{"name": "test", "cache_control": {"type": "ephemeral", "ttl": ttl}}]
    request["system"][0]["cache_control"] = {"type": "ephemeral", "ttl": "1h"}
    request["messages"][0]["content"] = [{"type": "text", "text": "hello", "cache_control": {"type": "ephemeral"}}]
    result = project_request(request, profile(), endpoint="messages")
    assert "cache_ttl_order" not in result.transformations
    assert result.body["tools"] == request["tools"]
    assert at(result.body, "messages", 0) == request["messages"][0]


def test_automatic_cache_and_opaque_tool_payload_are_not_rewritten():
    request = logical()
    request["system"][0]["cache_control"] = {"type": "ephemeral", "ttl": "1h"}
    request["messages"][0]["content"] = [
        {"type": "text", "text": "hello", "cache_control": {"type": "ephemeral", "ttl": "5m"}}
    ]
    request["cache_control"] = {"type": "ephemeral", "ttl": "5m"}
    request["messages"][1]["content"][1]["input"] = {"cache_control": {"type": "ephemeral", "ttl": "5m"}}
    result = project_request(request, profile(), endpoint="messages")
    assert result.body["cache_control"] == request["cache_control"]
    assert at(result.body, "messages", 2, "content", 1, "input") == request["messages"][1]["content"][1]["input"]
    assert "cache_ttl_order" in result.transformations


@pytest.mark.parametrize("billing", ["cch=first; cc_prompt_id=main", "cch=changed; entrypoint=teammate"])
def test_billing_first_native_cache_prefix_is_preserved(billing):
    request = logical()
    request["system"].insert(0, {"type": "text", "text": f"x-anthropic-billing-header: {billing}"})
    headers = {
        "user-agent": "claude-cli/2.1.290 (external, cli)",
        "x-app": "cli",
        "x-stainless-lang": "js",
        "anthropic-beta": "oauth-2025-04-20",
    }
    native = recognize_native(headers, version="2.1.282", has_identity=has_native_identity(request))
    assert native
    projected = project_request(request, profile(native=native), endpoint="messages")
    assert projected.body == request
    assert projected.transformations == ()
    assert not recognize_native({}, version="2.1.282", has_identity=has_native_identity(request))
    request["system"].reverse()
    assert not has_native_identity(request)


def test_unlisted_model_receives_system_turn_instructions():
    request = logical("claude-haiku-5-5")
    projected = project_request(request, profile(), endpoint="messages")
    assert at(projected.body, "messages", 1) == {"role": "system", "content": request["system"]}
    assert projected.feature_betas == (MID_SYSTEM_BETA,)
    assert "mid_system_instructions" in projected.transformations


def test_server_artifacts_reject_unsafe_relocation():
    request = logical()
    request["messages"][1]["content"][1]["type"] = "server_tool_use"
    with pytest.raises(ClaudeError, match="server-tool"):
        project_request(request, profile(), endpoint="messages")


def test_native_hints_and_negotiation_are_not_synthesized():
    incoming = {
        "x-client-request-id": "caller-request",
        "x-stainless-retry-count": "2",
        "x-stainless-helper-method": "stream",
        "x-stainless-async": "async",
        "x-claude-code-agent-id": "agent",
        "x-claude-code-parent-agent-id": "parent",
        "x-claude-code-compaction": "true",
        "x-claude-code-context-compacted": "true",
        "x-claude-code-request-class": "helper",
        "x-claude-code-agent-type": "subagent",
        "x-claude-code-prev-tool-durations": "12",
        "anthropic-beta": " future-feature-2026-09-26, oauth-2025-04-20 ",
        "Cookie": "secret",
        "X-Anthropic-Additional-Protection": "unreviewed",
        "Accept-Encoding": "unsupported",
        "X-Claude-Remote-Session-Id": "remote",
    }
    snapshot = profile(native=True)
    output = snapshot.headers("token", endpoint="messages", incoming=incoming)
    for name, value in incoming.items():
        if name.startswith("x-"):
            assert output[name] == value
    assert snapshot.request_id != output["x-client-request-id"]
    assert output["anthropic-beta"] == "future-feature-2026-09-26,oauth-2025-04-20"
    assert (
        not {"cookie", "accept-encoding", "x-anthropic-additional-protection", "x-claude-remote-session-id"}
        & output.keys()
    )
    synthesized = profile().headers("token", endpoint="messages", incoming=incoming, stream=True)
    assert synthesized["x-stainless-retry-count"] == "0"
    assert "x-stainless-helper-method" not in synthesized
    assert "x-claude-code-agent-id" not in synthesized


def test_session_projection_scopes_parent_and_leaves_other_fields():
    parent = "c51daabc-b9d3-41c2-859b-7d9c321f20e5"
    child = "bf31a05a-97cd-4b4d-aebd-b70898a26ead"
    body = {
        "metadata": {
            "user_id": json.dumps(
                {
                    "device_id": "device",
                    "account_uuid": "account",
                    "session_id": child,
                    "parent_session_id": parent,
                    "extra": "preserved",
                }
            ),
            "other": "retained",
        }
    }
    original = deepcopy(body)
    snapshot = profile(conversation_id=child)
    assert project_session(body, snapshot, source_id="account-a", account_uuid="serving-uuid", client_scope="key-a")
    identity = session_metadata(body)
    assert identity is not None
    assert identity["session_id"] == snapshot.session_id
    assert identity["parent_session_id"] == profile(conversation_id=parent).session_id
    # A pooled grant presents its own account, never the client's original one.
    assert identity["account_uuid"] == "serving-uuid"
    assert identity["device_id"] == "device" and identity["extra"] == "preserved"
    assert body["metadata"]["other"] == "retained"
    assert original != body


def test_native_request_without_metadata_is_not_given_session_identity():
    body: dict[str, JsonValue] = {"messages": []}
    assert not project_session(body, profile(native=True), source_id="a", account_uuid="uuid", client_scope="key")
    assert "metadata" not in body


@pytest.mark.parametrize("raw", ["opaque", "[]", "{}", '{"session_id":"bad","device_id":"d"}', 12])
def test_unsupported_session_metadata_is_explicit(raw):
    with pytest.raises(ClaudeError, match="session metadata"):
        session_metadata({"metadata": {"user_id": raw}})


def test_helper_recognition_is_bounded_and_count_tokens_is_separate():
    session = "bf31a05a-97cd-4b4d-aebd-b70898a26ead"
    body = {
        "model": "claude-haiku-4-5-20251001",
        "max_tokens": 1,
        "messages": [{"role": "user", "content": "probe"}],
        "metadata": {"user_id": json.dumps({"session_id": session, "device_id": "d"})},
    }
    headers = {"x-claude-code-session-id": session}
    assert has_helper_identity(body, headers, count_tokens=False)
    assert not has_helper_identity(body, {}, count_tokens=False)
    body["max_tokens"] = 100
    assert not has_helper_identity(body, headers, count_tokens=False)
    assert has_helper_identity({}, {}, count_tokens=True)
