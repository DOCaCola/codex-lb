"""Messages response and SSE lifecycle projection onto Responses events."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field
from functools import reduce
from typing import cast

from pydantic import BaseModel, Field, model_validator

from app.core.openai.memory_citation import MemoryCitationEscaper, escape_memory_citation_mentions
from app.core.types import JsonValue
from app.core.utils.request_id import get_request_id
from app.modules.claude.capabilities import uses_progress_display
from app.modules.claude.code_mode import CODE_MODE_EXEC, code_mode_helper, custom_tool_input
from app.modules.claude.credentials import ClaudeError
from app.modules.claude.opaque import ClaudeOpaqueState, OpaqueScope
from app.modules.claude.search import url_citations
from app.modules.claude.signature import ThinkingKind, thinking_kind
from app.modules.claude.tool_names import ClaudeToolNames, ToolIdentity
from app.modules.claude.tool_schema import MAX_TOOL_ARGUMENT_BYTES

logger = logging.getLogger(__name__)
_LOGGABLE_TOOL_NAME = re.compile(r"[A-Za-z0-9_-]{1,128}")
_LOGGABLE_REFUSAL_CATEGORY = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_EXECUTABLE_ITEMS = frozenset({"function_call", "custom_tool_call", "tool_search_call"})
# Stops that cut the turn short, mapped to their Responses incomplete reason. pause_turn and an
# exhausted context window leave unfinished output, as truncation does.
INCOMPLETE_STOP_REASONS = {
    "max_tokens": "max_output_tokens",
    "pause_turn": "max_output_tokens",
    "model_context_window_exceeded": "max_output_tokens",
}
# A refusal is the safety classifier declining the request, and the same model usually declines it
# again. It fails as the Responses prompt-policy error, which clients do not retry. Reported as
# content_filter, a sampling filter, Codex retries the declined request with added guidance.
REFUSAL_ERROR_CODE = "invalid_prompt"
_STOP_REASONS = frozenset({"end_turn", "stop_sequence", "tool_use", "refusal", *INCOMPLETE_STOP_REASONS})
# The Responses phase of the assistant message still open when Claude stops. A clean end is the
# turn's answer; a truncated stop leaves the phase unknown, as Codex's protocol allows.
_TERMINAL_PHASES = {"end_turn": "final_answer", "stop_sequence": "final_answer", "tool_use": "commentary"}


class Usage(BaseModel):
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cache_read_input_tokens: int = Field(default=0, ge=0)
    cache_creation_input_tokens: int | None = Field(default=None, ge=0)
    cache_creation_5m_input_tokens: int | None = Field(default=None, ge=0)
    cache_creation_1h_input_tokens: int | None = Field(default=None, ge=0)
    reasoning_tokens: int | None = Field(default=None, ge=0)
    # Server-side compaction passes. Anthropic bills them but leaves them out of the top-level counts,
    # reporting them only as ``compaction`` entries of ``iterations``.
    compaction: Usage | None = None

    @model_validator(mode="before")
    @classmethod
    def cache_creation_detail(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        detail = value.get("cache_creation")
        result = dict(value)
        output_details = value.get("output_tokens_details")
        if isinstance(output_details, dict) and "thinking_tokens" in output_details:
            result["reasoning_tokens"] = output_details["thinking_tokens"]
        iterations = value.get("iterations")
        if isinstance(iterations, list):
            passes = [
                Usage.model_validate(entry)
                for entry in iterations
                if isinstance(entry, dict) and entry.get("type") == "compaction"
            ]
            if passes:
                result["compaction"] = reduce(Usage.plus, passes)
        if not isinstance(detail, dict):
            return result
        five = detail.get("ephemeral_5m_input_tokens")
        one_hour = detail.get("ephemeral_1h_input_tokens")
        total = value.get("cache_creation_input_tokens")
        if total is None and isinstance(five, int) and isinstance(one_hour, int):
            total = five + one_hour
        elif total is None and (five is not None or one_hour is not None):
            raise ValueError("Claude cache creation total is missing")
        return {
            **result,
            **({"cache_creation_input_tokens": total} if total is not None else {}),
            "cache_creation_5m_input_tokens": five,
            "cache_creation_1h_input_tokens": one_hour,
        }

    def merged(self, update: dict[str, JsonValue], *, cache_ttl: str | None) -> Usage:
        """Apply a cumulative ``message_delta`` usage update.

        Server-tool sampling rounds raise the cumulative cache-write total without restating its 5m/1h
        split, so the ``message_start`` split covers only the first round (sub2api #8412). The writes then
        belong to the request's single cache lifetime; with mixed lifetimes the split is unknown.
        """
        merged = Usage.model_validate({**self.model_dump(), **update})
        total = merged.cache_creation_input_tokens
        if "cache_creation" in update or total == self.cache_creation_input_tokens:
            return merged
        known = total is not None and cache_ttl is not None
        return merged.model_copy(
            update={
                "cache_creation_5m_input_tokens": (total if cache_ttl == "5m" else 0) if known else None,
                "cache_creation_1h_input_tokens": (total if cache_ttl == "1h" else 0) if known else None,
            }
        )

    def responses(self) -> dict[str, JsonValue]:
        """The client's usage: the context it continues from, without compaction passes."""
        total_input = self.input_tokens + self.cache_read_input_tokens + (self.cache_creation_input_tokens or 0)
        details: dict[str, JsonValue] = {
            "cached_tokens": self.cache_read_input_tokens,
        }
        if self.cache_creation_input_tokens is not None:
            details["cache_creation_tokens"] = self.cache_creation_input_tokens
        if self.cache_creation_5m_input_tokens is not None:
            details["cache_creation_5m_tokens"] = self.cache_creation_5m_input_tokens
        if self.cache_creation_1h_input_tokens is not None:
            details["cache_creation_1h_tokens"] = self.cache_creation_1h_input_tokens
        result: dict[str, JsonValue] = {
            "input_tokens": total_input,
            "output_tokens": self.output_tokens,
            "total_tokens": total_input + self.output_tokens,
            "input_tokens_details": details,
        }
        if self.reasoning_tokens is not None:
            result["output_tokens_details"] = {"reasoning_tokens": self.reasoning_tokens}
        return result

    def billed(self) -> Usage:
        """Everything Anthropic charges the request for, compaction passes included."""
        return self if self.compaction is None else self.plus(self.compaction)

    def plus(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_input_tokens=self.cache_read_input_tokens + other.cache_read_input_tokens,
            cache_creation_input_tokens=_reported_sum(
                self.cache_creation_input_tokens, other.cache_creation_input_tokens
            ),
            cache_creation_5m_input_tokens=_split_sum(
                (self, self.cache_creation_5m_input_tokens), (other, other.cache_creation_5m_input_tokens)
            ),
            cache_creation_1h_input_tokens=_split_sum(
                (self, self.cache_creation_1h_input_tokens), (other, other.cache_creation_1h_input_tokens)
            ),
            reasoning_tokens=_reported_sum(self.reasoning_tokens, other.reasoning_tokens),
        )


def _reported_sum(*counts: int | None) -> int | None:
    reported = [count for count in counts if count is not None]
    return sum(reported) if reported else None


def _split_sum(*parts: tuple[Usage, int | None]) -> int | None:
    """Sum one cache lifetime's writes; unknown when any side wrote cache without stating its split."""
    if any(count is None and usage.cache_creation_input_tokens for usage, count in parts):
        return None
    return _reported_sum(*(count for _, count in parts))


def _tool_name_hash(name: str) -> str:
    return hashlib.sha256(name.encode("utf-8", errors="surrogatepass")).hexdigest()[:12]


def _loggable_tool_name(name: str) -> str:
    return name if _LOGGABLE_TOOL_NAME.fullmatch(name) else "#" + _tool_name_hash(name)


def _declared_tools(tools: ClaudeToolNames) -> str:
    """The request's tools as wire=client entries, logged only when Claude calls an undeclared one."""
    entries = []
    for wire, identity in tools.by_wire.items():
        client = _loggable_tool_name(identity.name)
        if identity.namespace is not None:
            client = f"{_loggable_tool_name(identity.namespace)}/{client}"
        kind = "(custom)" if identity.custom else "(search)" if identity.search else ""
        entries.append(f"{wire}={client}{kind}")
    return ",".join(entries)


def _shows_output(event: dict[str, JsonValue]) -> bool:
    """Whether the client renders this event as output: answer text, a progress update or a tool call."""
    if event["type"] == "response.output_text.delta":
        return True
    if event["type"] not in ("response.output_item.added", "response.output_item.done"):
        return False
    return cast(dict[str, JsonValue], event["item"])["type"] != "reasoning"


@dataclass
class ResponsesProjection:
    scope: OpaqueScope
    tools: ClaudeToolNames
    opaque: ClaudeOpaqueState
    search_enabled: bool = False
    # Readable thinking streams as the reasoning item's summary.
    show_summary: bool = False
    # Progress updates are delivered as commentary. Chat Completions has no commentary phase, so there
    # they stay in the reasoning text.
    present_updates: bool = True
    # The thinking display sent upstream and the reasoning summary the client requested.
    thinking_display: JsonValue = None
    reasoning_summary: JsonValue = None
    # Searches the request resumes, by call ID: the original search item ID and its deferred call. Anthropic
    # runs them first, so their results open this response without a call of their own.
    deferred_searches: dict[str, tuple[str, dict[str, JsonValue]]] = field(default_factory=dict)
    response_id: str = ""
    created_at: int = field(default_factory=lambda: int(time.time()))
    sequence: int = 0
    blocks: dict[int, dict[str, JsonValue]] = field(default_factory=dict)
    outputs: dict[int, dict[str, JsonValue]] = field(default_factory=dict)
    # Output index of each block's item. A presented progress update adds its commentary copy
    # after its own item, so later blocks shift by the number of copies before them.
    slots: dict[int, int] = field(default_factory=dict)
    shift: int = 0
    progress_update_count: int = 0
    # What each completed thinking block's signature says it is, by content index.
    thinking_kinds: dict[int, ThinkingKind | None] = field(default_factory=dict)
    partial_json: dict[int, str] = field(default_factory=dict)
    partial_json_bytes: dict[int, int] = field(default_factory=dict)
    # The client tool behind each tool_use block, by content index.
    called_tools: dict[int, ToolIdentity] = field(default_factory=dict)
    # Consecutive text blocks form one assistant message, one output_text part per block (block
    # index -> output index, part index). Claude marks no message phase, and Codex keeps only
    # final_answer messages when forking a thread, so the message's done event waits until the
    # next block or the stop reason shows whether more work follows (opencodex d2cc3f65e).
    text_parts: dict[int, tuple[int, int]] = field(default_factory=dict)
    # Memory-citation escaping of each open text block, by content index.
    text_escapers: dict[int, MemoryCitationEscaper] = field(default_factory=dict)
    open_message: int | None = None
    search_calls: dict[str, tuple[int, dict[str, JsonValue]]] = field(default_factory=dict)
    block_types: Counter[str] = field(default_factory=Counter)
    usage: Usage = field(default_factory=Usage)
    # Cache lifetime of the body actually sent, which attributes cumulative cache writes (see Usage.merged).
    cache_ttl: str | None = None
    stop_reason: str | None = None
    refusal_category: str | None = None
    refusal_explanation: str | None = None
    # Events from the first completed tool call onward. Clients run a call on its done event, so a
    # call is only released once the stop reason shows the turn was not refused.
    held: list[dict[str, JsonValue]] | None = None
    # Whether any item reached the client as done; the client commits those items to its history.
    delivered_output: bool = False
    # Client-visible timing on the monotonic clock, from projection creation just before the request is sent:
    # when readable thinking and visible output first reached the client, and its longest silence. Logged at
    # the stop so a long silent think can be told apart from summaries that streamed but showed no heading.
    opened_at: float = field(default_factory=time.monotonic)
    last_released_at: float | None = None
    first_reasoning_at: float | None = None
    first_visible_at: float | None = None
    longest_gap: float = 0.0
    started: bool = False
    stopped: bool = False

    @property
    def refused_delivered_output(self) -> bool:
        """A refusal after items were committed: their history must not be replayed to Claude."""
        return self.stopped and self.stop_reason == "refusal" and self.delivered_output

    def event(self, kind: str, **fields: JsonValue) -> dict[str, JsonValue]:
        result: dict[str, JsonValue] = {"type": kind, "sequence_number": self.sequence, **fields}
        self.sequence += 1
        return result

    def envelope(self, status: str) -> dict[str, JsonValue]:
        incomplete = {"reason": INCOMPLETE_STOP_REASONS[str(self.stop_reason)]} if status == "incomplete" else None
        error = {"code": REFUSAL_ERROR_CODE, "message": self.refusal_message()} if status == "failed" else None
        return {
            "id": self.response_id,
            "object": "response",
            "created_at": self.created_at,
            "model": self.scope.model,
            "status": status,
            "output": list(self.outputs.values()),
            "usage": self.usage.responses(),
            "error": error,
            "incomplete_details": incomplete,
        }

    def refusal_message(self) -> str:
        # Anthropic's explanation is display text, unstable by design; it is shown, never parsed.
        category = f" ({self.refusal_category})" if self.refusal_category else ""
        explanation = f" {self.refusal_explanation}" if self.refusal_explanation else ""
        return (
            f"Claude's safeguards declined this request{category}.{explanation} "
            "Edit or rephrase your last message, or continue with a different model."
        )

    def _item(self, index: int, block: dict[str, JsonValue], *, final: bool) -> dict[str, JsonValue]:
        item_id = f"{self.response_id}_{index}"
        kind = block.get("type")
        if kind == "text":
            # Completed by _close_message once its phase is known.
            return {
                "id": item_id,
                "type": "message",
                "role": "assistant",
                "status": "in_progress",
                "content": [
                    {"type": "output_text", "text": block.get("text", ""), "annotations": url_citations(block)}
                ],
            }
        if kind == "server_tool_use":
            if not self.search_enabled or block.get("name") != "web_search" or not isinstance(block.get("id"), str):
                raise ClaudeError("Claude returned an undeclared server tool")
            arguments = block.get("input", {})
            if not isinstance(arguments, dict) or (final and not isinstance(arguments.get("query"), str)):
                raise ClaudeError("Invalid Claude search query")
            return {
                "id": item_id,
                "type": "web_search_call",
                "status": "searching" if final else "in_progress",
                "action": {"type": "search", "query": arguments.get("query", "")},
            }
        if kind == "web_search_tool_result":
            call_id = block.get("tool_use_id")
            if not isinstance(call_id, str) or (
                call_id not in self.search_calls and call_id not in self.deferred_searches
            ):
                raise ClaudeError("Claude search result has no matching server call")
            content = block.get("content")
            if not isinstance(content, list):
                raise ClaudeError("Claude web search failed")
            for result in content:
                if not isinstance(result, dict) or result.get("type") != "web_search_result":
                    raise ClaudeError("Unsupported Claude web search result")
            result_item: dict[str, JsonValue] = {"id": item_id, "type": "reasoning", "summary": []}
            if final:
                if call_id in self.search_calls:
                    call_index, call = self.search_calls[call_id]
                    search_id = self.outputs[call_index]["id"]
                else:
                    search_id, call = self.deferred_searches[call_id]
                result_item["encrypted_content"] = self.opaque.encode(
                    self.scope,
                    {
                        "type": "web_search",
                        "item_id": search_id,
                        "blocks": [call, block],
                    },
                )
            return result_item
        if kind in ("thinking", "redacted_thinking"):
            result: dict[str, JsonValue] = {"id": item_id, "type": "reasoning", "summary": []}
            if final:
                presented = self._progress_update(index, block) is not None
                if (
                    self.show_summary
                    and not presented
                    and kind == "thinking"
                    and isinstance(block.get("thinking"), str)
                ):
                    result["summary"] = [{"type": "summary_text", "text": block["thinking"]}]
                result["encrypted_content"] = self.opaque.encode(self.scope, block, presented=presented)
            return result
        if kind == "tool_use":
            name = block.get("name")
            identity = self.tools.resolve(name) if isinstance(name, str) else None
            # A nested code-mode helper Claude called by name is the exec program that calls it.
            helper = code_mode_helper(self.tools, name) if identity is None and isinstance(name, str) else None
            if helper is not None:
                identity = self.tools.identity(CODE_MODE_EXEC)
            if identity is None:
                logger.warning(
                    "claude_undeclared_tool source_id=%s model=%s response_id=%s content_index=%d "
                    "declared_count=%d tool_name=%s tool_name_hash=%s declared_tools=%s",
                    self.scope.source_id,
                    self.scope.model,
                    self.response_id,
                    index,
                    len(self.tools),
                    name if isinstance(name, str) and _LOGGABLE_TOOL_NAME.fullmatch(name) else None,
                    _tool_name_hash(name) if isinstance(name, str) else None,
                    _declared_tools(self.tools),
                )
                raise ClaudeError("Claude returned an undeclared tool")
            self.called_tools[index] = identity
            arguments = block.get("input", {})
            if not isinstance(arguments, dict):
                raise ClaudeError("Claude tool input must be an object")
            if identity.search:
                # Codex runs only client-executed searches, with arguments as a JSON object.
                if final and identity.arguments is not None:
                    arguments = identity.arguments.decode(arguments)
                return {
                    "id": item_id,
                    "type": "tool_search_call",
                    "call_id": block.get("id"),
                    "execution": "client",
                    "status": "completed" if final else "in_progress",
                    "arguments": arguments if final else {},
                }
            result = {
                "id": item_id,
                "call_id": block.get("id"),
                "name": identity.name,
                "type": "custom_tool_call" if identity.custom else "function_call",
                "status": "completed" if final else "in_progress",
            }
            if identity.namespace is not None:
                result["namespace"] = identity.namespace
            if identity.custom:
                tool_input = custom_tool_input(self.tools, identity, arguments, helper)
                if final and (tool_input.repairs or tool_input.shell_shaped):
                    logger.info(
                        "claude_tool_input_repair source_id=%s model=%s response_id=%s content_index=%d "
                        "tool=%s recovered_from=%s repairs=%s shell_shaped=%s",
                        self.scope.source_id,
                        self.scope.model,
                        self.response_id,
                        index,
                        _loggable_tool_name(identity.name),
                        _loggable_tool_name(helper) if helper is not None else None,
                        ",".join(tool_input.repairs) or "none",
                        tool_input.shell_shaped,
                    )
                result["input"] = tool_input.text
            else:
                if final and identity.arguments is not None:
                    arguments = identity.arguments.decode(arguments)
                result["arguments"] = json.dumps(arguments, ensure_ascii=False, separators=(",", ":")) if final else ""
                if identity.encrypted_arguments:
                    result["encrypted_function_args"] = []
            return result
        raise ClaudeError("Claude returned an unsupported content block")

    def _progress_update(self, index: int, block: dict[str, JsonValue]) -> str | None:
        """The readable text of a completed progress update.

        Under ``display: "updates"`` only those blocks carry text; under ``summarized`` reasoning does
        too, and the block's signature tells them apart.
        """
        if not self.present_updates or block.get("type") != "thinking":
            return None
        if self.thinking_display != "updates" and self.thinking_kinds[index] != "narration":
            return None
        text = block.get("thinking")
        return text if isinstance(text, str) and text else None

    def _present_update(self, index: int, slot: int, text: str) -> list[dict[str, JsonValue]]:
        """Deliver a progress update as its own commentary message right after its signed carrier."""
        text = escape_memory_citation_mentions(text)
        copy_slot = slot + 1
        self.shift += 1
        self.progress_update_count += 1
        part: dict[str, JsonValue] = {"type": "output_text", "text": "", "annotations": []}
        message: dict[str, JsonValue] = {
            "id": f"{self.response_id}_{index}_update",
            "type": "message",
            "role": "assistant",
            "status": "in_progress",
            "content": [deepcopy(part)],
        }
        events = [
            self.event("response.output_item.added", output_index=copy_slot, item=deepcopy(message)),
            self.event(
                "response.content_part.added",
                item_id=message["id"],
                output_index=copy_slot,
                content_index=0,
                part=deepcopy(part),
            ),
            self.event(
                "response.output_text.delta", item_id=message["id"], output_index=copy_slot, content_index=0, delta=text
            ),
            self.event(
                "response.output_text.done", item_id=message["id"], output_index=copy_slot, content_index=0, text=text
            ),
        ]
        part["text"] = text
        message.update(status="completed", phase="commentary", content=[deepcopy(part)])
        self.outputs[copy_slot] = message
        events.append(
            self.event(
                "response.content_part.done", item_id=message["id"], output_index=copy_slot, content_index=0, part=part
            )
        )
        events.append(self.event("response.output_item.done", output_index=copy_slot, item=deepcopy(message)))
        return events

    def consume(self, event: dict[str, JsonValue]) -> list[dict[str, JsonValue]]:
        events = self._translate(event)
        if self.stopped:
            return events
        if self.held is not None:
            self.held.extend(events)
            return []
        self.delivered_output |= any(item["type"] == "response.output_item.done" for item in events)
        if events:
            self._mark_released(events)
        return events

    def _mark_released(self, events: list[dict[str, JsonValue]]) -> None:
        now = time.monotonic()
        if self.last_released_at is not None:
            self.longest_gap = max(self.longest_gap, now - self.last_released_at)
        self.last_released_at = now
        if self.first_reasoning_at is None and any(
            event["type"] == "response.reasoning_summary_text.delta" for event in events
        ):
            self.first_reasoning_at = now
        if self.first_visible_at is None and any(_shows_output(event) for event in events):
            self.first_visible_at = now

    def _elapsed_ms(self, moment: float | None) -> int | None:
        return None if moment is None else round((moment - self.opened_at) * 1000)

    def _close_message(self, phase: str | None) -> list[dict[str, JsonValue]]:
        index = self.open_message
        if index is None:
            return []
        self.open_message = None
        message = self.outputs[index]
        message["status"] = "completed"
        if phase is not None:
            message["phase"] = phase
        return [self.event("response.output_item.done", output_index=index, item=deepcopy(message))]

    def interrupt(self) -> list[dict[str, JsonValue]]:
        """Close the finished message of a stream ending without a stop reason; its phase stays unknown.

        Output held behind an executable call is never delivered, so nothing is closed while holding.
        """
        if self.held is not None:
            return []
        events = self._close_message(None)
        self.delivered_output |= bool(events)
        return events

    def _translate(self, event: dict[str, JsonValue]) -> list[dict[str, JsonValue]]:
        kind = event.get("type")
        if self.stopped:
            raise ClaudeError("Claude emitted events after its terminal event")
        if kind == "ping":
            return []
        if kind == "error":
            closing = self.interrupt()
            self.stopped = True
            return [*closing, self.event("error", error=event.get("error"))]
        if kind == "message_start":
            message = event.get("message")
            if self.started or not isinstance(message, dict) or not isinstance(message.get("id"), str):
                raise ClaudeError("Invalid Claude message_start")
            self.started = True
            self.response_id = "resp_" + str(message["id"])
            self.usage = Usage.model_validate(message.get("usage", {}))
            return [
                self.event("response.created", response=self.envelope("in_progress")),
                self.event("response.in_progress", response=self.envelope("in_progress")),
            ]
        if not self.started:
            raise ClaudeError("Claude stream did not begin with message_start")
        if kind == "message_delta":
            delta = event.get("delta")
            if not isinstance(delta, dict) or not isinstance(delta.get("stop_reason"), str):
                raise ClaudeError("Invalid Claude message_delta")
            self.stop_reason = str(delta["stop_reason"])
            details = delta.get("stop_details")
            if isinstance(details, dict):
                category, explanation = details.get("category"), details.get("explanation")
                if isinstance(category, str):
                    self.refusal_category = (
                        category if _LOGGABLE_REFUSAL_CATEGORY.fullmatch(category) else "unrecognized"
                    )
                if isinstance(explanation, str) and explanation.strip():
                    self.refusal_explanation = explanation.strip()
            update = event.get("usage", {})
            if not isinstance(update, dict):
                raise ClaudeError("Invalid Claude stream usage")
            self.usage = self.usage.merged(update, cache_ttl=self.cache_ttl)
            return []
        if kind == "message_stop":
            return self._stop()
        index = event.get("index")
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            raise ClaudeError("Invalid Claude content index")
        if kind == "content_block_start":
            block = event.get("content_block")
            if not isinstance(block, dict) or index != self.block_types.total():
                raise ClaudeError("Invalid Claude content_block_start")
            self.block_types[str(block.get("type"))] += 1
            self.blocks[index] = deepcopy(block)
            if block.get("type") == "text":
                # A whole (non-streamed) block arrives with its text; streamed ones start empty.
                escaper = self.text_escapers[index] = MemoryCitationEscaper()
                self.blocks[index]["text"] = escaper.push(str(block.get("text", "")))
            part: JsonValue = {"type": "output_text", "text": "", "annotations": []}
            if block.get("type") == "text" and self.open_message is not None:
                message = self.outputs[self.open_message]
                content = message["content"]
                assert isinstance(content, list)
                self.text_parts[index] = (self.open_message, len(content))
                content.append(deepcopy(part))
                return [
                    self.event(
                        "response.content_part.added",
                        item_id=message["id"],
                        output_index=self.open_message,
                        content_index=len(content) - 1,
                        part=part,
                    )
                ]
            item = self._item(index, block, final=False)
            slot = index + self.shift
            self.slots[index] = slot
            self.outputs[slot] = item
            # Any other valid block after the message proves more work follows in this turn.
            events = self._close_message("commentary")
            events.append(self.event("response.output_item.added", output_index=slot, item=deepcopy(item)))
            if block.get("type") == "server_tool_use":
                events.append(self.event("response.web_search_call.in_progress", item_id=item["id"], output_index=slot))
            if block.get("type") == "thinking" and self.show_summary:
                events.append(
                    self.event(
                        "response.reasoning_summary_part.added",
                        item_id=item["id"],
                        output_index=slot,
                        summary_index=0,
                        part={"type": "summary_text", "text": ""},
                    )
                )
            if block.get("type") == "text":
                self.text_parts[index] = (slot, 0)
                events.append(
                    self.event(
                        "response.content_part.added",
                        item_id=item["id"],
                        output_index=slot,
                        content_index=0,
                        part=part,
                    )
                )
            return events
        if index not in self.blocks:
            raise ClaudeError("Claude stream refers to an unopened content block")
        block = self.blocks[index]
        if kind == "content_block_delta":
            delta = event.get("delta")
            if not isinstance(delta, dict):
                raise ClaudeError("Invalid Claude content delta")
            delta_type = delta.get("type")
            if delta_type == "citations_delta" and block.get("type") == "text":
                citations = block.setdefault("citations", [])
                if not isinstance(citations, list):
                    raise ClaudeError("Invalid Claude citations")
                citations.append(delta.get("citation"))
                annotation = url_citations(block)[-1]
                message_index, part_index = self.text_parts[index]
                return [
                    self.event(
                        "response.output_text.annotation.added",
                        item_id=self.outputs[message_index]["id"],
                        output_index=message_index,
                        content_index=part_index,
                        annotation_index=len(citations) - 1,
                        annotation=annotation,
                    )
                ]
            if delta_type == "input_json_delta" and block.get("type") in ("tool_use", "server_tool_use"):
                piece = delta.get("partial_json")
                if not isinstance(piece, str):
                    raise ClaudeError("Invalid Claude tool JSON delta")
                if not piece:
                    # Claude streams argument-less calls as one empty fragment; the block keeps its start input.
                    return []
                identity = self.called_tools.get(index)
                wrapped = identity is not None and identity.arguments is not None
                if wrapped:
                    size = self.partial_json_bytes.get(index, 0) + len(piece.encode())
                    if size > MAX_TOOL_ARGUMENT_BYTES:
                        raise ClaudeError("Claude wrapped tool arguments exceeded the size limit")
                    self.partial_json_bytes[index] = size
                self.partial_json[index] = self.partial_json.get(index, "") + piece
                if wrapped:
                    return []  # The private envelope must never reach client deltas.
                slot = self.slots[index]
                item = self.outputs[slot]
                if item["type"] in ("custom_tool_call", "web_search_call", "tool_search_call"):
                    return []  # Their input is decoded and delivered whole when the block completes.
                return [
                    self.event(
                        "response.function_call_arguments.delta", item_id=item["id"], output_index=slot, delta=piece
                    )
                ]
            field_name = {"text_delta": "text", "thinking_delta": "thinking", "signature_delta": "signature"}.get(
                str(delta_type)
            )
            if field_name is None or not isinstance(delta.get(field_name), str):
                raise ClaudeError("Unsupported Claude content delta")
            valid_type = "text" if field_name == "text" else "thinking"
            if block.get("type") != valid_type:
                raise ClaudeError("Claude delta does not match its content block")
            if field_name == "text":
                text = self.text_escapers[index].push(str(delta[field_name]))
                block["text"] = str(block.get("text", "")) + text
                if not text:
                    return []
                message_index, part_index = self.text_parts[index]
                return [
                    self.event(
                        "response.output_text.delta",
                        item_id=self.outputs[message_index]["id"],
                        output_index=message_index,
                        content_index=part_index,
                        delta=text,
                    )
                ]
            block[field_name] = str(block.get(field_name, "")) + str(delta[field_name])
            if field_name == "thinking" and self.show_summary:
                return [
                    self.event(
                        "response.reasoning_summary_text.delta",
                        item_id=self.outputs[self.slots[index]]["id"],
                        output_index=self.slots[index],
                        summary_index=0,
                        delta=delta[field_name],
                    )
                ]
            return []
        if kind != "content_block_stop":
            raise ClaudeError("Unsupported Claude stream event")
        if index in self.partial_json:
            self.partial_json_bytes.pop(index, None)
            try:
                raw = self.partial_json.pop(index)
                identity = self.called_tools.get(index)
                block["input"] = (
                    identity.arguments.parse(raw)
                    if identity is not None and identity.arguments is not None
                    else json.loads(raw)
                )
            except ValueError as exc:
                raise ClaudeError("Claude returned invalid tool JSON") from exc
        if block.get("type") == "text":
            self.blocks.pop(index)
            message_index, part_index = self.text_parts.pop(index)
            message = self.outputs[message_index]
            events: list[dict[str, JsonValue]] = []
            tail = self.text_escapers.pop(index).flush()
            if tail:
                block["text"] = str(block.get("text", "")) + tail
                events.append(
                    self.event(
                        "response.output_text.delta",
                        item_id=message["id"],
                        output_index=message_index,
                        content_index=part_index,
                        delta=tail,
                    )
                )
            part = {"type": "output_text", "text": block.get("text", ""), "annotations": url_citations(block)}
            content = message["content"]
            assert isinstance(content, list)
            content[part_index] = part
            self.open_message = message_index
            return [
                *events,
                self.event(
                    "response.output_text.done",
                    item_id=message["id"],
                    output_index=message_index,
                    content_index=part_index,
                    text=part["text"],
                ),
                self.event(
                    "response.content_part.done",
                    item_id=message["id"],
                    output_index=message_index,
                    content_index=part_index,
                    part=deepcopy(part),
                ),
            ]
        if block.get("type") == "thinking":
            self.thinking_kinds[index] = thinking_kind(str(block.get("signature", "")))
        item = self._item(index, self.blocks.pop(index), final=True)
        slot = self.slots[index]
        self.outputs[slot] = item
        events = []
        if block.get("type") == "server_tool_use":
            call_id = block["id"]
            assert isinstance(call_id, str)
            if call_id in self.search_calls:
                raise ClaudeError("Duplicate Claude server call")
            self.search_calls[call_id] = (slot, deepcopy(block))
            return [self.event("response.web_search_call.searching", item_id=item["id"], output_index=slot)]
        if block.get("type") == "web_search_tool_result":
            call_id = block["tool_use_id"]
            assert isinstance(call_id, str)
            if call_id in self.search_calls:
                call_index, _ = self.search_calls.pop(call_id)
                search_item = self.outputs[call_index]
                search_item["status"] = "completed"
                events.extend(
                    [
                        self.event(
                            "response.web_search_call.completed", item_id=search_item["id"], output_index=call_index
                        ),
                        self.event("response.output_item.done", output_index=call_index, item=deepcopy(search_item)),
                    ]
                )
            # A resumed search's item was delivered by the response that deferred it.
        if item["type"] == "function_call":
            identity = self.called_tools[index]
            if identity.arguments is not None:
                events.append(
                    self.event(
                        "response.function_call_arguments.delta",
                        item_id=item["id"],
                        output_index=slot,
                        delta=item["arguments"],
                    )
                )
            events.append(
                self.event(
                    "response.function_call_arguments.done",
                    item_id=item["id"],
                    output_index=slot,
                    arguments=item["arguments"],
                )
            )
        elif item["type"] == "custom_tool_call":
            events.extend(
                [
                    self.event(
                        "response.custom_tool_call_input.delta",
                        item_id=item["id"],
                        output_index=slot,
                        delta=item["input"],
                    ),
                    self.event(
                        "response.custom_tool_call_input.done",
                        item_id=item["id"],
                        output_index=slot,
                        input=item["input"],
                    ),
                ]
            )
        if block.get("type") == "thinking" and self.show_summary:
            # A progress update streamed here before its signature identified it. The done events carry
            # the part's authoritative text, which is empty then: the commentary copy shows the update.
            summary = item["summary"]
            assert isinstance(summary, list)
            part = summary[0] if summary else {"type": "summary_text", "text": ""}
            assert isinstance(part, dict)
            events.extend(
                [
                    self.event(
                        "response.reasoning_summary_text.done",
                        item_id=item["id"],
                        output_index=slot,
                        summary_index=0,
                        text=part["text"],
                    ),
                    self.event(
                        "response.reasoning_summary_part.done",
                        item_id=item["id"],
                        output_index=slot,
                        summary_index=0,
                        part=deepcopy(part),
                    ),
                ]
            )
        if item["type"] in _EXECUTABLE_ITEMS and self.held is None:
            self.held = []
        events.append(self.event("response.output_item.done", output_index=slot, item=deepcopy(item)))
        update = self._progress_update(index, block)
        if update is not None:
            events.extend(self._present_update(index, slot, update))
        return events

    def _defer_searches(self) -> list[dict[str, JsonValue]]:
        """Close the searches Anthropic deferred beside a client tool call, with state holding only their call.

        Anthropic runs them once the client returns its tool results, and their results open that response
        (server-tools documentation, "Mixing server tools and client tools in one turn"). The state follows
        every content block.
        """
        events: list[dict[str, JsonValue]] = []
        position = self.block_types.total() + self.shift
        for call_index, call in self.search_calls.values():
            search_item = self.outputs[call_index]
            search_item["status"] = "in_progress"
            events.append(self.event("response.output_item.done", output_index=call_index, item=deepcopy(search_item)))
            state: dict[str, JsonValue] = {"id": f"{self.response_id}_{position}", "type": "reasoning", "summary": []}
            events.append(self.event("response.output_item.added", output_index=position, item=deepcopy(state)))
            state["encrypted_content"] = self.opaque.encode(
                self.scope, {"type": "web_search", "item_id": search_item["id"], "blocks": [call]}
            )
            self.outputs[position] = state
            events.append(self.event("response.output_item.done", output_index=position, item=deepcopy(state)))
            position += 1
        self.search_calls.clear()
        return events

    def _stop(self) -> list[dict[str, JsonValue]]:
        open_types = Counter(str(block.get("type")) for block in self.blocks.values())
        open_summary = ",".join(f"{kind}:{count}" for kind, count in sorted(open_types.items())) or "none"
        # Anthropic defers searches only beside a client tool call; any other pending search is unfinished.
        deferring = self.stop_reason == "tool_use" and bool(self.called_tools) and not self.blocks
        pending_search = 0 if deferring else len(self.search_calls)
        deferred_search = len(self.search_calls) if deferring else 0
        unfinished = bool(self.blocks or pending_search)
        # Anthropic may decline mid-stream with a block still open; any other unfinished stop is malformed.
        refused = self.stop_reason == "refusal"
        valid = self.stop_reason in _STOP_REASONS and (not unfinished or refused)
        status = "failed" if refused else "incomplete" if self.stop_reason in INCOMPLETE_STOP_REASONS else "completed"
        holding = self.held is not None
        held = self.held or []
        self.held = None
        withheld = (
            {cast(int, event["output_index"]) for event in held if event["type"] == "response.output_item.done"}
            if refused
            else set()
        )
        # The terminal events go out now, releasing held calls unless the turn was refused.
        self._mark_released([] if refused else held)
        thinking_kinds = Counter(kind or "unknown" for kind in self.thinking_kinds.values())
        if thinking_kinds["unknown"] and uses_progress_display(self.scope.model):
            logger.warning(
                "claude_thinking_kind_unknown request_id=%s response_id=%s model=%s blocks=%d of=%d",
                get_request_id(),
                self.response_id,
                self.scope.model,
                thinking_kinds["unknown"],
                thinking_kinds.total(),
            )
        logger.info(
            "claude_message_stop request_id=%s response_id=%s model=%s stop_reason=%s status=%s "
            "blocks=%s output_tokens=%d open=%s pending_search=%d deferred_search=%d refusal_category=%s "
            "withheld=%d delivered_output=%s progress_updates=%d thinking_kinds=%s display=%s summary=%s "
            "first_reasoning_ms=%s first_visible_ms=%s longest_gap_ms=%d",
            get_request_id(),
            self.response_id,
            self.scope.model,
            self.stop_reason,
            status if valid else "invalid",
            ",".join(f"{kind}:{count}" for kind, count in sorted(self.block_types.items())) or "none",
            self.usage.output_tokens,
            open_summary,
            pending_search,
            deferred_search,
            self.refusal_category,
            len(withheld),
            self.delivered_output,
            self.progress_update_count,
            ",".join(f"{kind}:{count}" for kind, count in sorted(thinking_kinds.items())) or "none",
            self.thinking_display,
            self.reasoning_summary,
            self._elapsed_ms(self.first_reasoning_at),
            self._elapsed_ms(self.first_visible_at),
            round(self.longest_gap * 1000),
        )
        if not valid:
            if self.stop_reason is not None and self.stop_reason not in _STOP_REASONS:
                raise ClaudeError(f"Unknown Claude stop reason {self.stop_reason}")
            raise ClaudeError(
                f"Claude stopped with unfinished output (open={open_summary}, "
                f"pending_search={pending_search}, stop_reason={self.stop_reason})"
            )
        # Output a refusal cut off or held back is discarded, never closed: a done event would hand a
        # tool call from a refused turn to the client to run, and commit refused output to its history.
        # Output the client already committed is omitted from later requests (refusals.py). A message
        # finished before any held call is closed, as it was before its phase became deferrable.
        if refused:
            closing = [] if holding else self._close_message(None)
            self.delivered_output |= bool(closing)
        else:
            closing = self._close_message(_TERMINAL_PHASES.get(str(self.stop_reason)))
            if deferred_search:
                closing.extend(self._defer_searches())
        discarded = {
            self.text_parts[index][0] if index in self.text_parts else self.slots[index] for index in self.blocks
        }
        discarded.update(call_index for call_index, _ in self.search_calls.values())
        discarded.update(withheld)
        if self.open_message is not None:
            discarded.add(self.open_message)
        self.open_message = None
        for index in discarded:
            del self.outputs[index]
        self.blocks.clear()
        self.text_parts.clear()
        self.partial_json.clear()
        self.partial_json_bytes.clear()
        self.search_calls.clear()
        self.stopped = True
        if refused and held:
            # Held events are the stream's tail; the terminal takes the first discarded sequence number.
            self.sequence = cast(int, held[0]["sequence_number"])
            held = []
        return [*held, *closing, self.event(f"response.{status}", response=self.envelope(status))]

    def complete(self, message: dict[str, JsonValue]) -> dict[str, JsonValue]:
        content = message.get("content")
        if not isinstance(content, list):
            raise ClaudeError("Invalid Claude message content")
        self.consume({"type": "message_start", "message": {"id": message.get("id"), "usage": message.get("usage", {})}})
        for index, block in enumerate(content):
            self.consume({"type": "content_block_start", "index": index, "content_block": block})
            self.consume({"type": "content_block_stop", "index": index})
        self.consume(
            {
                "type": "message_delta",
                "delta": {"stop_reason": message.get("stop_reason"), "stop_details": message.get("stop_details")},
                "usage": message.get("usage", {}),
            }
        )
        terminal = self.consume({"type": "message_stop"})[-1]["response"]
        assert isinstance(terminal, dict)
        return terminal
