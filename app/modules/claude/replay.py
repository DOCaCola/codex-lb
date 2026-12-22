"""Authenticated history provenance and target-specific Responses projection."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.external_task_input import is_external_task_input
from app.core.openai.reasoning import CLAUDE_REASONING_PREFIX
from app.core.types import JsonValue
from app.modules.claude.capabilities import account_bound_thinking, reads_thinking
from app.modules.claude.opaque import ClaudeOpaqueState, SignedBlock
from app.modules.claude.search import (
    assistant_history_message,
    claude_search_text,
    deferred_search,
    openai_search_text,
    search_replay,
)
from app.modules.model_sources.compaction import source_compaction_history

logger = logging.getLogger(__name__)


def _last_user_index(items: list[JsonValue]) -> int:
    # Task envelopes are user turns; paired tool outputs are not.
    return max(
        (
            index
            for index, item in enumerate(items)
            if isinstance(item, dict)
            and (
                (item.get("role") == "user" and item.get("type", "message") == "message")
                or is_external_task_input(item)
            )
        ),
        default=-1,
    )


def _active_turn_start(items: list[JsonValue], *, compaction: bool) -> int:
    """Index from which reasoning belongs to the turn Claude continues."""
    if not compaction:
        return _last_user_index(items)
    # The summarizer instruction is not a client turn. Compacting a turn that
    # ended with an assistant message is equivalent to starting a new one.
    history = source_compaction_history(items)
    final = history[-1] if history else None
    if isinstance(final, dict) and final.get("role") == "assistant" and final.get("type", "message") == "message":
        return len(history)
    return _last_user_index(history)


def project_foreign_replay(
    payload: dict[str, JsonValue],
    *,
    require_complete_history: bool = False,
    native_prefix: str = CLAUDE_REASONING_PREFIX,
    provider: str = "claude",
) -> dict[str, JsonValue]:
    """Preserve portable reasoning without treating foreign ciphertext as the target provider's state."""
    items = payload.get("input")
    if not isinstance(items, list):
        return payload
    active_start = _active_turn_start(items, compaction=require_complete_history)
    projected: list[JsonValue] = []
    converted = 0
    omitted = 0
    active = 0
    for index, item in enumerate(items):
        if not isinstance(item, dict) or item.get("type") != "reasoning":
            projected.append(item)
            continue
        param = f"input[{index}]"
        token = item.get("encrypted_content")
        if token is not None and not isinstance(token, str):
            raise ClientPayloadError(
                "Reasoning encrypted_content must be text", param=param, code="invalid_provider_history"
            )
        if isinstance(token, str) and token.startswith(native_prefix):
            projected.append(item)
            continue
        texts: list[str] = []
        for field, kind in (("summary", "summary_text"), ("content", "reasoning_text")):
            parts = item.get(field)
            if parts is None:
                continue
            if not isinstance(parts, list):
                raise ClientPayloadError(
                    f"Reasoning {field} must be an array", param=f"{param}.{field}", code="invalid_provider_history"
                )
            field_texts: list[str] = []
            for part in parts:
                if not isinstance(part, dict) or part.get("type") != kind or not isinstance(part.get("text"), str):
                    raise ClientPayloadError(
                        f"Reasoning {field} cannot be represented as assistant text",
                        param=f"{param}.{field}",
                        code="nonportable_provider_history",
                    )
                text = part["text"]
                assert isinstance(text, str)
                if text.strip():
                    field_texts.append(text)
            # Some clients mirror the same text into summary and content.
            if field == "summary" or field_texts != texts:
                texts.extend(field_texts)
        if texts:
            projected.append(
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": text} for text in texts],
                }
            )
        else:
            # Keep item positions stable for subsequent signed-history diagnostics.
            # Foreign private state has no wire representation for this provider;
            # the original encrypted item remains in retained logical history.
            projected.append({"type": "reasoning", "summary": []})
        if token and not texts:
            omitted += 1
        else:
            converted += 1
        if index >= active_start:
            active += 1
    if not converted and not omitted:
        return payload
    logger.info("%s_foreign_history_projection converted=%d omitted=%d active=%d", provider, converted, omitted, active)
    return {**payload, "input": projected}


def has_claude_replay(items: JsonValue) -> bool:
    return isinstance(items, list) and any(
        isinstance(item, dict)
        and isinstance(token := item.get("encrypted_content"), str)
        and token.startswith(CLAUDE_REASONING_PREFIX)
        for item in items
    )


def project_native_replay(
    items: list[JsonValue],
    opaque: ClaudeOpaqueState,
    *,
    client_scope: str,
) -> list[JsonValue]:
    """Translate Claude state for OpenAI; never relabel opaque Claude state as OpenAI."""
    envelopes: dict[int, SignedBlock] = {}
    # Search call item ID -> (envelope index, readable projection).
    searches: dict[str, tuple[int, str]] = {}
    # Search items whose call Anthropic deferred; an answered one is projected from its result pair.
    deferred: set[str] = set()
    for index, item in enumerate(items):
        token = item.get("encrypted_content") if isinstance(item, dict) else None
        if not isinstance(token, str) or not token.startswith(CLAUDE_REASONING_PREFIX):
            continue
        param = f"input[{index}]"
        try:
            envelope = opaque.authenticate(token, client_scope=client_scope)
        except ClientPayloadError as exc:
            raise ClientPayloadError(str(exc), param=param, code=exc.code) from exc
        assert isinstance(item, dict)
        if item.get("type") != "reasoning":
            raise ClientPayloadError(
                "Claude reasoning envelope must belong to a reasoning item",
                param=param,
                code="invalid_provider_history",
            )
        if envelope.block["type"] == "web_search":
            item_id, blocks = search_replay(envelope.block)
            if deferred_search(blocks):
                deferred.add(item_id)
            else:
                searches[item_id] = (index, claude_search_text(blocks))
        envelopes[index] = envelope
    projected: list[JsonValue] = []
    omitted = searched = unanswered = 0
    for index, item in enumerate(items):
        envelope = envelopes.get(index)
        if envelope is None:
            call_id = item.get("id") if isinstance(item, dict) and item.get("type") == "web_search_call" else None
            if isinstance(call_id, str) and call_id in searches:
                projected.append(assistant_history_message(searches.pop(call_id)[1]))
                searched += 1
            elif isinstance(call_id, str) and call_id in deferred:
                unanswered += 1  # The search never ran.
            else:
                projected.append(item)
            continue
        # OpenAI accepts reasoning only as its own encrypted state, so Claude thinking has no native
        # representation; search state travels as its call's projection.
        if envelope.block["type"] != "web_search":
            omitted += 1
    if searches:
        raise ClientPayloadError(
            "Claude search state has no matching search item",
            param=f"input[{min(position for position, _ in searches.values())}]",
            code="invalid_provider_history",
        )
    if omitted or searched or unanswered:
        logger.info(
            "claude_native_history_projection thinking_omitted=%d search_projected=%d search_unanswered=%d",
            omitted,
            searched,
            unanswered,
        )
    return projected


@dataclass(frozen=True)
class ReplayBlock:
    index: int
    envelope: SignedBlock
    # Belongs to the turn Claude continues.
    strict: bool


def _presented_copy(items: list[JsonValue], block: ReplayBlock) -> int | None:
    """Index of the unedited commentary copy that follows a presented progress update, if the client kept it."""
    if not block.envelope.presented or block.index + 1 >= len(items):
        return None
    item = items[block.index + 1]
    if (
        not isinstance(item, dict)
        or item.get("type", "message") != "message"
        or item.get("role") != "assistant"
        or item.get("phase") not in (None, "commentary")
        or not isinstance(content := item.get("content"), list)
    ):
        return None
    texts: list[str] = []
    for part in content:
        if (
            not isinstance(part, dict)
            or part.get("type") != "output_text"
            or not isinstance(text := part.get("text"), str)
        ):
            return None
        texts.append(text)
    return block.index + 1 if "".join(texts) == block.envelope.block.get("thinking") else None


@dataclass(frozen=True)
class ClaudeReplay:
    blocks: tuple[ReplayBlock, ...]
    # Only active server search binds the account; signed thinking is portable.
    owner_source_id: str | None
    preferred_source_id: str | None
    # Summarization reads completed thinking the target cannot read as text.
    readable_history: bool

    def project(
        self, payload: dict[str, JsonValue], *, source_id: str, model: str, identity_generation: int = 1
    ) -> dict[str, JsonValue]:
        items = payload.get("input")
        if not isinstance(items, list):
            return payload
        replaced: dict[int, JsonValue | None] = {}
        converted = omitted = searched = unanswered = presented = 0
        # Claude search calls replayed natively, and projections of those that cannot be.
        native_searches: set[str] = set()
        foreign_searches: dict[str, str] = {}
        # Foreign search items whose call Anthropic deferred; an answered one is projected from its result pair.
        foreign_deferred: set[str] = set()
        for block in self.blocks:
            envelope = block.envelope
            same_account = (envelope.source_id, envelope.identity_generation) == (source_id, identity_generation)
            native = same_account and envelope.model == model
            if envelope.block["type"] == "web_search":
                if native:
                    native_searches.add(search_replay(envelope.block)[0])
                    continue
                if block.strict:
                    raise ClientPayloadError(
                        "Active Claude search requires its original account identity and model; "
                        "resend portable context",
                        param=f"input[{block.index}]",
                        code="nonportable_provider_history",
                    )
                item_id, blocks = search_replay(envelope.block)
                if deferred_search(blocks):
                    foreign_deferred.add(item_id)
                else:
                    foreign_searches[item_id] = claude_search_text(blocks)
                replaced[block.index] = None
                continue
            # Anthropic accepts signed thinking from any Claude model or account and drops
            # blocks the target cannot read, so forwarding it keeps the history append-only.
            # Only a summarizer must read completed thinking the target would drop: that of a
            # model it cannot read, or an account-bound model's from another account. Converting
            # readable thinking would rewrite the cached prefix and unbind the signed blocks after it.
            readable = reads_thinking(model, envelope.model) and (
                same_account or not account_bound_thinking(envelope.model)
            )
            copy = _presented_copy(items, block)
            if readable or block.strict or not self.readable_history:
                if copy is not None:
                    # The signed block carries the update; its visible copy would repeat it as text.
                    replaced[copy] = None
                    presented += 1
                continue
            if copy is not None:
                # The copy already holds the update as portable assistant text.
                replaced[block.index] = None
                converted += 1
                continue
            text = envelope.block.get("thinking") if envelope.block["type"] == "thinking" else None
            assert text is None or isinstance(text, str)
            if text:
                replaced[block.index] = assistant_history_message(text)
                converted += 1
            else:
                replaced[block.index] = None
                omitted += 1
        for index, item in enumerate(items):
            if not isinstance(item, dict) or item.get("type") != "web_search_call":
                continue
            call_id = item.get("id")
            if isinstance(call_id, str) and call_id in native_searches:
                continue
            if isinstance(call_id, str) and call_id in foreign_deferred and call_id not in foreign_searches:
                replaced[index] = None  # The search never ran.
                unanswered += 1
                continue
            # Calls without a Claude envelope come from another provider (OpenAI hosted search).
            text = (
                foreign_searches.pop(call_id)
                if isinstance(call_id, str) and call_id in foreign_searches
                else openai_search_text(item)
            )
            replaced[index] = assistant_history_message(text)
            searched += 1
        if foreign_searches:
            raise ClientPayloadError(
                "Claude search state has no matching search item", param="input", code="invalid_provider_history"
            )
        if not replaced:
            return payload
        logger.info(
            "claude_reasoning_projection converted=%d omitted=%d search_projected=%d search_unanswered=%d "
            "progress_copies=%d",
            converted,
            omitted,
            searched,
            unanswered,
            presented,
        )
        projected: list[JsonValue] = []
        for index, item in enumerate(items):
            if index not in replaced:
                projected.append(item)
            elif (text_item := replaced[index]) is not None:
                projected.append(text_item)
        return {**payload, "input": projected}


def authenticate_replay(
    payload: dict[str, JsonValue],
    opaque: ClaudeOpaqueState,
    *,
    model: str,
    client_scope: str,
    require_complete_history: bool = False,
) -> ClaudeReplay:
    items = payload.get("input")
    if not isinstance(items, list):
        return ClaudeReplay((), None, None, require_complete_history)
    active_start = _active_turn_start(items, compaction=require_complete_history)
    blocks: list[ReplayBlock] = []
    owner: str | None = None
    preferred: str | None = None
    for index, item in enumerate(items):
        if not isinstance(item, dict) or item.get("type") != "reasoning":
            continue
        token = item.get("encrypted_content")
        if not isinstance(token, str):
            continue
        try:
            envelope = opaque.authenticate(token, client_scope=client_scope)
        except ClientPayloadError as exc:
            raise ClientPayloadError(str(exc), param=f"input[{index}]", code=exc.code) from exc
        strict = index >= active_start
        if strict and envelope.block["type"] == "web_search":
            if envelope.model != model:
                raise ClientPayloadError(
                    "Active Claude search requires its original model",
                    param=f"input[{index}]",
                    code="nonportable_provider_history",
                )
            if owner is not None and owner != envelope.source_id:
                raise ClientPayloadError(
                    "Active Claude search contains conflicting account owners",
                    param=f"input[{index}]",
                    code="invalid_provider_history",
                )
            owner = envelope.source_id
        else:
            # Some models' thinking is readable only on its own account; it also holds the cache.
            preferred = envelope.source_id
        blocks.append(ReplayBlock(index, envelope, strict))
    return ClaudeReplay(tuple(blocks), owner, preferred, require_complete_history)
