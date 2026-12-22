import json
from copy import deepcopy

import pytest

from app.core.openai.exceptions import ClientPayloadError
from app.modules.claude.capabilities import reads_thinking
from app.modules.claude.opaque import PREFIX, OpaqueScope
from app.modules.claude.replay import authenticate_replay
from app.modules.model_sources.compaction import source_compaction_instruction
from tests.unit.test_claude_protocol import TASK_INPUT, codec, scope

pytestmark = pytest.mark.unit

# Sonnet 5.5 thinking is readable only on the account that produced it; Opus thinking on any account.
BOUND = OpaqueScope("source-a", "anthropic/claude-sonnet-5-5", "key-a")


def history(opaque, *, kind="thinking", completed=True, owner=None):
    token = opaque.encode(owner or scope(), {"type": kind, "thinking": "private", "signature": "signed"})
    items = [{"type": "reasoning", "encrypted_content": token}, {"role": "assistant", "content": "answer"}]
    if completed:
        items.append({"role": "user", "content": "next"})
    return {"input": items}


def read(payload, opaque, *, require_complete_history=False, **overrides):
    return authenticate_replay(
        payload,
        opaque,
        model=overrides.get("model", scope().model),
        client_scope=overrides.get("client_scope", "key-a"),
        require_complete_history=require_complete_history,
    )


def compact(payload):
    return {**payload, "input": [*payload["input"], source_compaction_instruction()]}


READABLE = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "private"}]}
SEARCH_TEXT = {
    "type": "message",
    "role": "assistant",
    "content": [{"type": "output_text", "text": "Web search: test\nSources:\n- Example — https://example.com"}],
}
SEARCH_CALL = {
    "type": "web_search_call",
    "id": "resp_search_0",
    "status": "completed",
    "action": {"type": "search", "query": "test"},
}


def search_history(opaque, *, completed=True):
    from tests.unit.test_claude_search import search_content

    token = opaque.encode(scope(), {"type": "web_search", "item_id": "resp_search_0", "blocks": search_content()[:2]})
    items = [SEARCH_CALL, {"type": "reasoning", "encrypted_content": token}, {"role": "assistant", "content": "answer"}]
    if completed:
        items.append({"role": "user", "content": "next"})
    return {"input": items}


def test_pre_replacement_envelopes_belong_to_original_identity():
    opaque = codec()
    token = PREFIX + opaque.encryptor.encrypt(
        json.dumps(
            {
                "source_id": scope().source_id,
                "model": scope().model,
                "client_scope": scope().client_scope,
                "block": {"type": "thinking", "thinking": "earlier detail", "signature": "signed"},
            }
        )
    ).decode("ascii")
    assert opaque.authenticate(token, client_scope=scope().client_scope).identity_generation == 1


@pytest.mark.parametrize("kind", ["thinking", "redacted_thinking"])
@pytest.mark.parametrize("completed", [True, False], ids=["completed", "active"])
def test_signed_thinking_moves_unchanged_and_projection_is_immutable(kind, completed):
    opaque = codec()
    payload = history(opaque, kind=kind, completed=completed)
    original = deepcopy(payload)
    replay = read(payload, opaque)
    assert replay.owner_source_id is None
    assert replay.preferred_source_id == "source-a"
    assert replay.project(payload, source_id="source-a", model=scope().model) == payload
    assert replay.project(payload, source_id="source-b", model=scope().model) == payload
    switched = read(payload, opaque, model="other")
    assert switched.preferred_source_id == "source-a"
    assert switched.project(payload, source_id="source-b", model="other") == payload
    assert payload == original


def test_active_search_cannot_move():
    opaque = codec()
    payload = search_history(opaque, completed=False)
    replay = read(payload, opaque)
    assert replay.owner_source_id == "source-a"
    with pytest.raises(ClientPayloadError, match="original account identity and model") as moved:
        replay.project(payload, source_id="source-b", model=scope().model)
    assert (moved.value.code, moved.value.param) == ("nonportable_provider_history", "input[1]")
    with pytest.raises(ClientPayloadError, match="original model") as switched:
        read(payload, opaque, model="other")
    assert (switched.value.code, switched.value.param) == ("nonportable_provider_history", "input[1]")


@pytest.mark.parametrize("compaction", [False, True])
def test_completed_search_moves_as_readable_text(caplog, compaction):
    opaque = codec()
    payload = search_history(opaque)
    if compaction:
        payload = compact(payload)
    original = deepcopy(payload)
    replay = read(payload, opaque, require_complete_history=compaction)
    assert replay.owner_source_id is None
    assert replay.preferred_source_id == "source-a"
    assert replay.project(payload, source_id="source-a", model=scope().model) == payload
    with caplog.at_level("INFO"):
        moved = replay.project(payload, source_id="source-b", model=scope().model)["input"]
    assert moved == [SEARCH_TEXT, *payload["input"][2:]]
    assert "converted=0 omitted=0 search_projected=1" in caplog.text
    switched = read(payload, opaque, model="other", require_complete_history=compaction)
    assert switched.project(payload, source_id="source-a", model="other")["input"] == moved
    assert payload == original


@pytest.mark.parametrize("completed", [True, False])
def test_foreign_search_becomes_readable_text_in_any_turn(completed):
    native = {**SEARCH_CALL, "id": "ws_native"}
    payload = {"input": [{"role": "user", "content": "look it up"}, native, {"role": "assistant", "content": "answer"}]}
    if completed:
        payload["input"].append({"role": "user", "content": "next"})
    original = deepcopy(payload)
    projected = read(payload, codec()).project(payload, source_id="source-a", model=scope().model)["input"]
    text = {**SEARCH_TEXT, "content": [{"type": "output_text", "text": "Web search: test"}]}
    assert projected == [payload["input"][0], text, *payload["input"][2:]]
    assert payload == original


def test_moved_search_state_without_its_call_fails():
    opaque = codec()
    payload = search_history(opaque)
    del payload["input"][0]
    with pytest.raises(ClientPayloadError, match="no matching search item"):
        read(payload, opaque).project(payload, source_id="source-b", model=scope().model)


def deferred_search_history(opaque, *, answered):
    from tests.unit.test_claude_search import search_content

    def state(blocks):
        token = opaque.encode(scope(), {"type": "web_search", "item_id": "resp_search_0", "blocks": blocks})
        return {"type": "reasoning", "encrypted_content": token}

    items = [
        {**SEARCH_CALL, "status": "in_progress"},
        state(search_content()[:1]),
        {"type": "function_call", "call_id": "toolu_lookup", "name": "lookup", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "toolu_lookup", "output": "found"},
    ]
    if answered:
        items.append(state(search_content()[:2]))
    return {"input": [*items, {"role": "assistant", "content": "answer"}, {"role": "user", "content": "next"}]}


@pytest.mark.parametrize("answered", [True, False])
def test_moved_deferred_search_is_projected_once_or_omitted(caplog, answered):
    opaque = codec()
    payload = deferred_search_history(opaque, answered=answered)
    original = deepcopy(payload)
    replay = read(payload, opaque)
    assert replay.project(payload, source_id="source-a", model=scope().model) == payload
    with caplog.at_level("INFO"):
        moved = replay.project(payload, source_id="source-b", model=scope().model)["input"]
    calls = payload["input"][2:4]
    tail = payload["input"][-2:]
    assert moved == ([SEARCH_TEXT, *calls, *tail] if answered else [*calls, *tail])
    assert f"search_projected={int(answered)} search_unanswered={int(not answered)}" in caplog.text
    assert payload == original


def test_authentication_precedes_omission():
    opaque = codec()
    with pytest.raises(ClientPayloadError, match="another client") as rejected:
        read(history(opaque), opaque, client_scope="other")
    assert (rejected.value.code, rejected.value.param) == ("invalid_provider_history", "input[0]")


def test_mixed_completed_owners_are_not_conflicting():
    opaque = codec()
    payload = history(opaque)
    other = opaque.encode(OpaqueScope("source-b", scope().model, "key-a"), {"type": "thinking"})
    payload["input"].insert(1, {"type": "reasoning", "encrypted_content": other})
    replay = read(payload, opaque)
    assert replay.owner_source_id is None
    assert replay.preferred_source_id == "source-b"
    assert replay.project(payload, source_id="source-b", model=scope().model) == payload


def test_tampered_completed_state_is_not_discarded():
    opaque = codec()
    payload = history(opaque)
    payload["input"][0]["encrypted_content"] = "claude-v1.invalid"
    with pytest.raises(ClientPayloadError):
        read(payload, opaque, model="other")


def test_conflicting_active_search_owners_fail():
    opaque = codec()
    payload = search_history(opaque, completed=False)
    other = opaque.encode(OpaqueScope("source-b", scope().model, "key-a"), {"type": "web_search", "item_id": "x"})
    payload["input"].append({"type": "reasoning", "encrypted_content": other})
    with pytest.raises(ClientPayloadError, match="conflicting account owners") as rejected:
        read(payload, opaque)
    assert rejected.value.code == "invalid_provider_history"


def test_active_thinking_does_not_bind_its_account():
    opaque = codec()
    payload = history(opaque, completed=False)
    other = opaque.encode(OpaqueScope("source-b", "other", "key-a"), {"type": "thinking", "signature": "s"})
    payload["input"].append({"type": "reasoning", "encrypted_content": other})
    replay = read(payload, opaque)
    assert replay.owner_source_id is None
    assert replay.preferred_source_id == "source-b"
    assert replay.project(payload, source_id="source-c", model=scope().model) == payload


@pytest.mark.parametrize("completed", [True, False], ids=["new_user_turn", "closed_assistant_turn"])
def test_compaction_prefers_signed_owner_and_reads_thinking_elsewhere(caplog, completed):
    opaque = codec()
    payload = compact(history(opaque, completed=completed, owner=BOUND))
    original = deepcopy(payload)
    replay = read(payload, opaque, model=BOUND.model, require_complete_history=True)
    assert replay.owner_source_id is None
    assert replay.preferred_source_id == "source-a"
    assert replay.project(payload, source_id="source-a", model=BOUND.model) == payload
    with caplog.at_level("INFO"):
        moved = replay.project(payload, source_id="source-b", model=BOUND.model)
    assert moved["input"] == [READABLE, *payload["input"][1:]]
    assert "converted=1 omitted=0" in caplog.text
    assert "private" not in caplog.text
    switched = read(payload, opaque, model="other", require_complete_history=True)
    assert switched.project(payload, source_id="source-a", model="other")["input"] == moved["input"]
    assert payload == original


def test_compaction_keeps_portable_thinking_signed_on_another_account():
    opaque = codec()
    payload = compact(history(opaque))
    replay = read(payload, opaque, require_complete_history=True)
    assert replay.project(payload, source_id="source-b", model=scope().model) == payload
    assert replay.project(payload, source_id="source-a", model=scope().model, identity_generation=2) == payload


@pytest.mark.parametrize("block", [{"type": "redacted_thinking", "data": "x"}, {"type": "thinking", "thinking": ""}])
def test_compaction_omits_unreadable_completed_state(block):
    opaque = codec()
    payload = compact(history(opaque))
    payload["input"][0]["encrypted_content"] = opaque.encode(scope(), block)
    replay = read(payload, opaque, model="other", require_complete_history=True)
    assert replay.project(payload, source_id="source-a", model="other")["input"] == payload["input"][1:]


@pytest.mark.parametrize(
    ("producer", "reader", "reads"),
    [
        ("claude-opus-5-5", "claude-opus-5-6", True),
        ("claude-opus-5-5", "claude-sonnet-5-6", True),
        ("claude-opus-5-5", "claude-sonnet-5-5", False),
        ("claude-opus-5-6", "claude-opus-5-5", False),
        ("claude-opus-5-6", "claude-opus-5-6-20261215", True),
        ("claude-sonnet-5-6", "claude-opus-5-6", True),
        ("claude-sonnet-5-5", "claude-opus-5-5", True),
        ("claude-haiku-5-5", "claude-sonnet-5-5", True),
        ("claude-sonnet-5-5", "claude-haiku-5-5", False),
        ("claude-fable-5-1", "claude-opus-5-6", False),
        ("claude-fable-5-2", "claude-opus-5-6", True),
        ("claude-sonnet-5", "claude-haiku-5-5", True),
        ("claude-haiku-4-5-20251001", "claude-opus-5-6", True),
        ("claude-unknown-9", "claude-opus-5-6", False),
    ],
)
def test_models_read_only_the_thinking_anthropic_lists(producer, reader, reads):
    assert reads_thinking(reader, producer) is reads


@pytest.mark.parametrize(
    ("producer", "source", "signed"),
    [
        ("anthropic/claude-opus-5-5", "source-a", True),
        ("anthropic/claude-opus-5-5", "source-b", True),
        ("anthropic/claude-sonnet-5-5", "source-a", True),
        ("anthropic/claude-sonnet-5-5", "source-b", False),
    ],
    ids=["same-account", "portable", "bound-same-account", "bound-other-account"],
)
def test_compaction_on_a_newer_model_forwards_the_thinking_it_reads(producer, source, signed):
    opaque = codec()
    payload = compact(history(opaque, owner=OpaqueScope("source-a", producer, "key-a")))
    model = "anthropic/claude-opus-5-6"
    replay = read(payload, opaque, model=model, require_complete_history=True)
    projected = replay.project(payload, source_id=source, model=model)["input"]
    assert projected == (payload["input"] if signed else [READABLE, *payload["input"][1:]])


def test_compaction_reads_conflicting_completed_owners():
    opaque = codec()
    payload = history(opaque, owner=BOUND)
    other = opaque.encode(OpaqueScope("source-b", BOUND.model, "key-a"), {"type": "thinking", "thinking": "second"})
    payload["input"].insert(1, {"type": "reasoning", "encrypted_content": other})
    payload = compact(payload)
    replay = read(payload, opaque, model=BOUND.model, require_complete_history=True)
    assert replay.owner_source_id is None
    projected = replay.project(payload, source_id="source-b", model=BOUND.model)["input"]
    assert projected[:2] == [READABLE, payload["input"][1]]


def test_compaction_forwards_active_thinking_signed():
    opaque = codec()
    payload = history(opaque, completed=False)
    payload["input"][1] = {"type": "function_call", "name": "read", "call_id": "call", "arguments": "{}"}
    payload["input"].append({"type": "function_call_output", "call_id": "call", "output": "ok"})
    payload = compact(payload)
    replay = read(payload, opaque, require_complete_history=True)
    assert replay.owner_source_id is None
    assert replay.project(payload, source_id="source-b", model=scope().model) == payload
    switched = read(payload, opaque, model="other", require_complete_history=True)
    assert switched.project(payload, source_id="source-a", model="other") == payload


@pytest.mark.parametrize("pairing", [{}, {"call_id": None}, {"call_id": ""}, {"call_id": " \t"}])
def test_external_task_completes_prior_thinking_for_compaction(pairing):
    opaque = codec()
    payload = history(opaque, completed=False)
    payload["input"].append({**TASK_INPUT, **pairing})
    payload = compact(payload)
    original = deepcopy(payload)
    replay = read(payload, opaque, model="other", require_complete_history=True)
    assert replay.owner_source_id is None
    assert replay.project(payload, source_id="source-b", model="other")["input"] == [READABLE, *payload["input"][1:]]
    assert payload == original


@pytest.mark.parametrize("overrides", [{"call_id": "real"}, {"call_id": 1}, {"namespace": None}, {"output": ""}])
def test_unrecognized_task_does_not_complete_thinking(overrides):
    opaque = codec()
    payload = history(opaque, completed=False)
    payload["input"].append({**TASK_INPUT, **overrides})
    payload = compact(payload)
    replay = read(payload, opaque, model="other", require_complete_history=True)
    assert replay.project(payload, source_id="source-b", model="other") == payload


def test_external_task_completes_search_without_moving_its_state():
    opaque = codec()
    payload = search_history(opaque, completed=False)
    payload["input"].append(TASK_INPUT)
    replay = read(payload, opaque)
    assert replay.owner_source_id is None
    moved = replay.project(payload, source_id="source-b", model=scope().model)["input"]
    assert moved == [SEARCH_TEXT, *payload["input"][2:]]
    assert "upstream-owned-opaque-data" not in str(moved)


def test_tool_output_does_not_complete_search():
    opaque = codec()
    payload = search_history(opaque, completed=False)
    payload["input"].append({"type": "function_call_output", "call_id": "call", "output": "ok"})
    assert read(payload, opaque).owner_source_id == "source-a"
    with pytest.raises(ClientPayloadError):
        read(payload, opaque).project(payload, source_id="source-b", model=scope().model)


def test_external_task_does_not_skip_signed_history_authentication():
    opaque = codec()
    payload = history(opaque, completed=False)
    payload["input"].append(TASK_INPUT)
    with pytest.raises(ClientPayloadError):
        read(payload, opaque, client_scope="other", model="other")


PROGRESS = {"type": "thinking", "thinking": "Checking the config next.", "signature": "sig-update"}
CALL = {"type": "function_call", "name": "lookup", "call_id": "call", "arguments": "{}"}


def _copy(text=PROGRESS["thinking"], **fields):
    return {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}], **fields}


def progress_history(opaque, copy, *, presented=True, completed=True, owner=None):
    token = opaque.encode(owner or scope(), PROGRESS, presented=presented)
    items = [{"role": "user", "content": "inspect"}, {"type": "reasoning", "encrypted_content": token}]
    items += [copy] if copy is not None else []
    items += [CALL, {"type": "function_call_output", "call_id": "call", "output": "ok"}]
    if completed:
        items.append({"role": "user", "content": "next"})
    return {"input": items}


@pytest.mark.parametrize(
    "copy",
    [_copy(phase="commentary", id="resp_m_1_update"), _copy(phase="commentary"), _copy()],
    ids=["with-id", "without-id", "without-phase"],
)
@pytest.mark.parametrize("target", ["source-a", "source-b"])
def test_unedited_progress_copy_is_dropped_when_the_signed_block_is_forwarded(caplog, copy, target):
    opaque = codec()
    payload = progress_history(opaque, copy)
    original = deepcopy(payload)
    with caplog.at_level("INFO"):
        projected = read(payload, opaque).project(payload, source_id=target, model=scope().model)["input"]
    assert projected == [payload["input"][0], payload["input"][1], *payload["input"][3:]]
    assert "progress_copies=1" in caplog.text
    assert payload == original


@pytest.mark.parametrize(
    "copy,presented",
    [
        (_copy("Checking the config, then tests.", phase="commentary"), True),
        (_copy(phase="final_answer"), True),
        (_copy(phase="commentary"), False),
        (None, True),
    ],
    ids=["edited", "final-answer", "legacy-envelope", "missing-copy"],
)
def test_progress_history_without_an_exact_copy_replays_as_sent(copy, presented):
    opaque = codec()
    payload = progress_history(opaque, copy, presented=presented)
    assert read(payload, opaque).project(payload, source_id="source-a", model=scope().model) == payload


def test_compaction_on_another_account_keeps_the_update_text_once():
    opaque = codec()
    payload = compact(progress_history(opaque, _copy(phase="commentary"), owner=BOUND))
    replay = read(payload, opaque, model=BOUND.model, require_complete_history=True)
    projected = replay.project(payload, source_id="source-b", model=BOUND.model)["input"]
    assert projected == [payload["input"][0], *payload["input"][2:]]
    assert str(projected).count(PROGRESS["thinking"]) == 1


def test_compaction_without_the_copy_converts_the_update_to_text():
    opaque = codec()
    payload = compact(progress_history(opaque, None, owner=BOUND))
    replay = read(payload, opaque, model=BOUND.model, require_complete_history=True)
    projected = replay.project(payload, source_id="source-b", model=BOUND.model)["input"]
    assert projected[1] == {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text", "text": PROGRESS["thinking"]}],
    }
