"""Names the prompt part that changed when a Claude request misses the cache or loses replayed thinking.

Claude caches a byte-exact prefix: tools, then system, then messages. A request
that reads nothing yet writes a large prefix means something early in that
prefix differs from the request that warmed it. Each conversation's latest
request is remembered as digests only, and a full miss is compared with it or,
for a forked side chat, with its parent session's latest request.

Signed thinking is bound to the same prefix. When Claude reports thinking it
dropped or kept despite a failed binding check (``input_transformations``), the
report is logged with the same comparison, so the reshaping that caused it is named.

Anthropic can also explain a miss itself. A request carrying ``diagnostics`` with
the previous message of the same conversation on the same account (the field
Claude Code sends, with the ``cache-diagnosis-2026-04-07`` beta) receives
``diagnostics.cache_miss_reason`` on ``message_start`` or ``message_delta``.
Translated requests carry it as CLIProxyAPI's do; Claude Code supplies its own.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter, OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass

from app.core.clock import REAL_CLOCK, Clock
from app.core.types import JsonValue
from app.modules.claude.billing import BILLING_PREFIX, billing_text

logger = logging.getLogger(__name__)

_UNCACHED_PARAMS = frozenset({"messages", "tools", "system", "metadata", "stream", "max_tokens", "diagnostics"})
_LISTED_NAMES = 8
_CAPACITY = 256
# A completed message is a diagnosis reference for as long as its 1-hour cache entry lives.
_DIAGNOSTICS_TTL_SECONDS = 3600.0
_DIAGNOSTICS_CAPACITY = 4096
CACHE_DIAGNOSIS_BETA = "cache-diagnosis-2026-04-07"


def _without_markers(value: JsonValue) -> JsonValue:
    if isinstance(value, dict):
        return {key: _without_markers(item) for key, item in value.items() if key != "cache_control"}
    if isinstance(value, list):
        return [_without_markers(item) for item in value]
    return value


def _digest(value: JsonValue) -> str:
    encoded = json.dumps(_without_markers(value), ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.blake2b(encoded, digest_size=8).hexdigest()


def _system_digest(system: JsonValue) -> str:
    text = billing_text(system)
    if text is not None:
        fields, newline, instructions = text[len(BILLING_PREFIX) :].partition("\n")
        # A previous-request ID first appears on the second turn. Ignore both
        # presence and value, but only inside the actual first billing line.
        stable = [
            part
            for part in fields.split(";")
            if part.strip()
            and not re.match(r"\s*(?:cc_prev_req|cc_prompt_id|cc_prompt_index|cc_turn_index|cch)\s*=", part)
        ]
        normalized = BILLING_PREFIX + ";".join(stable) + newline + instructions
        if isinstance(system, list) and isinstance(system[0], dict):
            system = [{**system[0], "text": normalized}, *system[1:]]
        else:
            system = normalized
    return _digest(system)


def _names(names: list[str]) -> str:
    listed = ",".join(names[:_LISTED_NAMES])
    return listed if len(names) <= _LISTED_NAMES else f"{listed},(+{len(names) - _LISTED_NAMES})"


@dataclass(frozen=True, slots=True)
class PrefixShape:
    source_id: str
    observed_at: float
    tools: tuple[tuple[str, str], ...]
    system: str
    params: tuple[tuple[str, str], ...]
    messages: tuple[str, ...]

    @classmethod
    def of(cls, body: dict[str, JsonValue], *, source_id: str, observed_at: float) -> PrefixShape:
        tools = body.get("tools")
        messages = body.get("messages")
        return cls(
            source_id=source_id,
            observed_at=observed_at,
            # Deferred tools stay outside the cached prefix; loading them through tool search keeps the cache.
            tools=tuple(
                (str(tool.get("name") or tool.get("type")), _digest(tool))
                for tool in (tools if isinstance(tools, list) else [])
                if isinstance(tool, dict) and not tool.get("defer_loading")
            ),
            system=_system_digest(body.get("system")),
            params=tuple((key, _digest(value)) for key, value in body.items() if key not in _UNCACHED_PARAMS),
            messages=tuple(
                _digest({"role": message.get("role"), "content": message.get("content")})
                for message in (messages if isinstance(messages, list) else [])
                if isinstance(message, dict)
            ),
        )


def _tool_change(reference: PrefixShape, current: PrefixShape) -> str:
    before = dict(reference.tools)
    after = dict(current.tools)
    added = [name for name in after if name not in before]
    removed = [name for name in before if name not in after]
    changed = [name for name, digest in after.items() if name in before and before[name] != digest]
    parts = [
        f"{label}:{_names(names)}"
        for label, names in (("added", added), ("removed", removed), ("changed", changed))
        if names
    ]
    if parts:
        return ";".join(parts)
    return "same" if reference.tools == current.tools else "reordered"


def _param_change(reference: PrefixShape, current: PrefixShape) -> str:
    before = dict(reference.params)
    after = dict(current.params)
    keys = sorted(key for key in before.keys() | after.keys() if before.get(key) != after.get(key))
    return f"changed({_names(keys)})" if keys else "same"


def _message_blocks(message: JsonValue) -> str:
    if not isinstance(message, dict):
        return "?"
    content = message.get("content")
    if isinstance(content, str):
        kinds = "text"
    elif isinstance(content, list):
        kinds = ",".join(str(block.get("type")) if isinstance(block, dict) else "?" for block in content)
    else:
        kinds = ""
    return f"{message.get('role')}[{kinds}]"


@dataclass(frozen=True, slots=True)
class DiagnosticsTicket:
    """The diagnosis reference one request was sent with, and its send order."""

    source_id: str
    conversation_id: str
    sequence: int
    previous_message_id: str | None


@dataclass(frozen=True, slots=True)
class _CompletedMessage:
    message_id: str
    sequence: int
    completed_at: float


class CacheLineage:
    def __init__(self, *, capacity: int = _CAPACITY, clock: Clock = REAL_CLOCK) -> None:
        self._capacity = capacity
        self._clock = clock
        self._shapes: OrderedDict[str, PrefixShape] = OrderedDict()
        self._completed: OrderedDict[tuple[str, str], _CompletedMessage] = OrderedDict()
        # A caller may explicitly continue an earlier completed message on the same branch.
        self._accepted: OrderedDict[tuple[str, str, str], float] = OrderedDict()
        self._sequence = 0

    def begin_diagnostics(self, *, source_id: str, conversation_id: str) -> DiagnosticsTicket:
        """Message IDs belong to one account, so a reference never crosses accounts."""
        self._sequence += 1
        key = (source_id, conversation_id)
        completed = self._completed.get(key)
        if completed is not None and self._clock.monotonic() - completed.completed_at > _DIAGNOSTICS_TTL_SECONDS:
            del self._completed[key]
            completed = None
        return DiagnosticsTicket(
            source_id=source_id,
            conversation_id=conversation_id,
            sequence=self._sequence,
            previous_message_id=completed.message_id if completed is not None else None,
        )

    def complete_diagnostics(self, ticket: DiagnosticsTicket, message_id: str) -> None:
        """Record a completed message; a request sent earlier never replaces a later one."""
        key = (ticket.source_id, ticket.conversation_id)
        accepted = (*key, message_id)
        self._accepted[accepted] = self._clock.monotonic()
        self._accepted.move_to_end(accepted)
        while len(self._accepted) > _DIAGNOSTICS_CAPACITY:
            self._accepted.popitem(last=False)
        current = self._completed.get(key)
        if current is not None and current.sequence > ticket.sequence:
            return
        self._completed[key] = _CompletedMessage(message_id, ticket.sequence, self._clock.monotonic())
        self._completed.move_to_end(key)
        while len(self._completed) > _DIAGNOSTICS_CAPACITY:
            self._completed.popitem(last=False)

    def accepts_predecessor(self, ticket: DiagnosticsTicket, message_id: str) -> bool:
        completed = self._accepted.get((ticket.source_id, ticket.conversation_id, message_id))
        return completed is not None and self._clock.monotonic() - completed <= _DIAGNOSTICS_TTL_SECONDS

    def observe(
        self,
        *,
        conversation_id: str,
        session_id: str | None,
        source_id: str,
        body: dict[str, JsonValue],
        usage: object,
        transformations: object = None,
    ) -> None:
        current = PrefixShape.of(body, source_id=source_id, observed_at=self._clock.monotonic())
        if conversation_id in self._shapes:
            relation, reference_id = "self", conversation_id
        else:
            relation, reference_id = "parent", session_id
        reference = self._shapes.get(reference_id) if reference_id else None
        written = _full_miss_write(usage)
        if reference is not None and written is not None:
            self._log(conversation_id, relation, reference_id, reference, current, body, written)
        entries = _binding_entries(transformations)
        if entries:
            _log_binding(conversation_id, relation, reference_id, reference, current, entries)
        self._shapes[conversation_id] = current
        self._shapes.move_to_end(conversation_id)
        while len(self._shapes) > self._capacity:
            self._shapes.popitem(last=False)

    def _log(
        self,
        conversation_id: str,
        relation: str,
        reference_id: str | None,
        reference: PrefixShape,
        current: PrefixShape,
        body: dict[str, JsonValue],
        written: int,
    ) -> None:
        divergence = _first_divergence(reference, current)
        messages = body.get("messages")
        divergent = (
            _message_blocks(messages[divergence]) if divergence is not None and isinstance(messages, list) else "-"
        )
        logger.info(
            "claude_cache_miss conversation_id=%s reference=%s reference_id=%s same_source=%s idle_s=%.0f "
            "cache_write=%s tools=%s system=%s params=%s messages=%d/%d first_divergence=%s divergent_message=%s",
            conversation_id,
            relation,
            reference_id,
            reference.source_id == current.source_id,
            current.observed_at - reference.observed_at,
            written,
            _tool_change(reference, current),
            "same" if reference.system == current.system else "changed",
            _param_change(reference, current),
            len(reference.messages),
            len(current.messages),
            "none" if divergence is None else divergence,
            divergent,
        )


def _first_divergence(reference: PrefixShape, current: PrefixShape) -> int | None:
    return next(
        (index for index, (a, b) in enumerate(zip(reference.messages, current.messages)) if a != b),
        None,
    )


def _binding_entries(transformations: object) -> list[dict[str, JsonValue]]:
    if not isinstance(transformations, list):
        return []
    return [entry for entry in transformations if isinstance(entry, dict)]


def _log_binding(
    conversation_id: str,
    relation: str,
    reference_id: str | None,
    reference: PrefixShape | None,
    current: PrefixShape,
    entries: list[dict[str, JsonValue]],
) -> None:
    # Types and reasons are Anthropic's own vocabulary; unknown ones are counted as reported.
    counts = Counter(f"{entry.get('type')}:{entry.get('reason')}" for entry in entries)
    if reference is None:
        comparison = "reference=none"
    else:
        divergence = _first_divergence(reference, current)
        comparison = (
            f"reference={relation} reference_id={reference_id} "
            f"same_source={reference.source_id == current.source_id} "
            f"idle_s={current.observed_at - reference.observed_at:.0f} "
            f"tools={_tool_change(reference, current)} "
            f"system={'same' if reference.system == current.system else 'changed'} "
            f"params={_param_change(reference, current)} "
            f"messages={len(reference.messages)}/{len(current.messages)} "
            f"first_divergence={'none' if divergence is None else divergence}"
        )
    logger.info(
        "claude_thinking_binding conversation_id=%s source_id=%s entries=%s first_path=%s %s",
        conversation_id,
        current.source_id,
        ",".join(f"{key}:{count}" for key, count in sorted(counts.items())),
        entries[0].get("path"),
        comparison,
    )


def _full_miss_write(usage: object) -> int | None:
    """Tokens written by a request that read nothing from the cache."""
    if not isinstance(usage, Mapping):
        return None
    written = usage.get("cache_creation_input_tokens")
    if usage.get("cache_read_input_tokens") == 0 and isinstance(written, int) and written > 0:
        return written
    return None


def report_cache_diagnosis(*, conversation_id: str, source_id: str, diagnostics: object) -> None:
    """Log Anthropic's own explanation of a miss; its types are logged as reported."""
    if not isinstance(diagnostics, Mapping):
        return
    reason = diagnostics.get("cache_miss_reason")
    if not isinstance(reason, Mapping):
        return
    logger.info(
        "claude_cache_diagnosis conversation_id=%s source_id=%s type=%s missed_input_tokens=%s",
        conversation_id,
        source_id,
        reason.get("type"),
        reason.get("cache_missed_input_tokens"),
    )


CACHE_LINEAGE = CacheLineage()
