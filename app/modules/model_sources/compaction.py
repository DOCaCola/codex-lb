from __future__ import annotations

from collections.abc import Mapping
from typing import TypeVar

from app.core.openai.additional_tools import ADDITIONAL_TOOLS
from app.core.openai.compaction import COMPACTION_PROMPT, lower_opaque_compaction_items_for_model_source
from app.core.openai.exceptions import ClientPayloadError
from app.core.openai.requests import ResponsesCompactRequest, ResponsesRequest, extract_input_file_ids
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_list, is_json_mapping

# Declarations the client sent with the conversation, including the Responses Lite
# bundles in its history. Providers render tools ahead of the messages, so a
# summarization turn without them misses the whole cached conversation. The cache
# key keeps OpenRouter on the provider endpoint that holds the cache.
_SOURCE_COMPACTION_CACHE_FIELDS = ("tools", "tool_choice", "parallel_tool_calls", "prompt_cache_key")
_SOURCE_COMPACTION_OUTPUT_TYPES = frozenset({"message", "reasoning"})
SOURCE_COMPACTION_TOOL_REMINDER = (
    "Do not call any tools. Respond with the summary as plain text only; tool calls will be rejected."
)
_TRUNCATED_STOP_REASONS = frozenset(
    {
        "blocklist",
        "content-filter",
        "content_filter",
        "image_safety",
        "language",
        "length",
        "malformed_function_call",
        "malformed_response",
        "max_output_tokens",
        "max_tokens",
        "model_context_window_exceeded",
        "model_context_window_exceeded_exception",
        "pause_turn",
        "prohibited_content",
        "recitation",
        "refusal",
        "safety",
        "spii",
        "unexpected_tool_call",
    }
)
_STOP_REASON_KEYS = ("finish_reason", "stop_reason", "stopReason")


class SourceCompactionResultError(ValueError):
    pass


class SourceCompactionEmptyError(SourceCompactionResultError):
    """The summarization turn completed without summary text, e.g. after spending its output on reasoning."""


_Item = TypeVar("_Item")


def source_compaction_instruction() -> dict[str, JsonValue]:
    return {
        "type": "message",
        "role": "user",
        "content": [
            {"type": "input_text", "text": COMPACTION_PROMPT},
            {"type": "input_text", "text": SOURCE_COMPACTION_TOOL_REMINDER},
        ],
    }


def source_compaction_history(items: list[_Item]) -> list[_Item]:
    """Return the client history of a built summarization request, without its instruction."""
    assert items and items[-1] == source_compaction_instruction(), "not a source compaction request"
    return items[:-1]


def build_source_compaction_request(payload: ResponsesCompactRequest, *, keep_tool_choice: bool) -> ResponsesRequest:
    """Build the summarization turn sent to a model source.

    The turn streams: a summary can take minutes to generate, and only a
    streamed source shows progress while it does, so the proxy keeps the
    client's idle timer alive and a client that leaves ends the generation.

    The turn carries the conversation's tool declarations unchanged so the
    source reuses the conversation's prompt cache. The instruction forbids tool
    calls and the result is rejected if the model calls one anyway. The tool
    choice also forbids them, except with ``keep_tool_choice`` for a source
    whose cached prefix depends on the client's choice.
    """
    # Native compact serialization reduces history to a provider-specific wire
    # budget. A source summarizer must see the complete materialized history.
    compact_payload = payload.model_dump(mode="json", exclude_none=True)
    for handle in ("previous_response_id", "conversation"):
        if compact_payload.get(handle) is not None:
            raise ClientPayloadError(
                f"Source compaction requires complete materialized history; resend the full input without {handle}.",
                param=handle,
                code="compaction_history_unavailable",
            )
    # Expanding retained history can reveal account-bound files that were
    # absent when the caller's original input was routed.
    if extract_input_file_ids(payload.input):
        raise ClientPayloadError(
            "Source compaction cannot read files uploaded to another account. Resend the file content inline.",
            param="input",
            code="compaction_history_unavailable",
        )
    # Validate checkpoints before removing control items so errors identify
    # their original index in the materialized input.
    lower_opaque_compaction_items_for_model_source(compact_payload)
    input_value = compact_payload.get("input")
    input_items = input_value if is_json_list(input_value) else [input_value]
    history = [item for item in input_items if not (is_json_mapping(item) and item.get("type") == "compaction_trigger")]
    source_payload: dict[str, JsonValue] = {
        "model": payload.model,
        "instructions": payload.instructions,
        "input": [*history, source_compaction_instruction()],
        "store": False,
        "stream": True,
        "truncation": "disabled",
    }
    if payload.reasoning is not None:
        source_payload["reasoning"] = payload.reasoning.model_dump(mode="json", exclude_none=True)
    if payload.service_tier is not None:
        source_payload["service_tier"] = payload.service_tier
    for field in _SOURCE_COMPACTION_CACHE_FIELDS:
        if field in compact_payload:
            source_payload[field] = compact_payload[field]
    if not keep_tool_choice:
        source_payload.pop("tool_choice", None)
        if source_payload.get("tools") or any(
            is_json_mapping(item) and item.get("type") == ADDITIONAL_TOOLS for item in history
        ):
            source_payload["tool_choice"] = "none"
    return ResponsesRequest.model_validate(source_payload)


def extract_completed_source_compaction_summary(payload: Mapping[str, JsonValue]) -> str:
    status = payload.get("status")
    if status != "completed":
        raise SourceCompactionResultError(f"source compaction did not complete (status: {status or 'unknown'})")
    incomplete_details = payload.get("incomplete_details")
    if (is_json_mapping(incomplete_details) and incomplete_details) or (
        incomplete_details is not None and not is_json_mapping(incomplete_details)
    ):
        raise SourceCompactionResultError("source compaction returned incomplete output")
    truncation_reason = _truncation_reason(payload)
    if truncation_reason is not None:
        raise SourceCompactionResultError(f"source compaction was truncated ({truncation_reason})")
    output = payload.get("output")
    if not is_json_list(output):
        raise SourceCompactionResultError("source compaction returned malformed output")
    text_parts: list[str] = []
    for item in output:
        if not is_json_mapping(item):
            raise SourceCompactionResultError("source compaction returned malformed output")
        item_type = item.get("type")
        if item_type not in _SOURCE_COMPACTION_OUTPUT_TYPES:
            raise SourceCompactionResultError(f"source compaction returned {item_type} output instead of a summary")
        if item_type != "message":
            continue
        item_status = item.get("status")
        if isinstance(item_status, str) and item_status != "completed":
            raise SourceCompactionResultError(f"source compaction message did not complete (status: {item_status})")
        truncation_reason = _truncation_reason(item)
        if truncation_reason is not None:
            raise SourceCompactionResultError(f"source compaction was truncated ({truncation_reason})")
        content = item.get("content")
        if not is_json_list(content):
            continue
        for part in content:
            if not is_json_mapping(part) or part.get("type") != "output_text":
                continue
            text = part.get("text")
            if isinstance(text, str):
                text_parts.append(text)
    summary = "".join(text_parts).strip()
    if not summary:
        raise SourceCompactionEmptyError("source compaction returned no summary text")
    return summary


def _truncation_reason(payload: Mapping[str, JsonValue]) -> str | None:
    for key in _STOP_REASON_KEYS:
        value = payload.get(key)
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in _TRUNCATED_STOP_REASONS:
                return normalized
    return None
