from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable, Mapping
from typing import cast

from app.core.errors import ResponseFailedEvent
from app.core.types import JsonValue
from app.core.utils.json_guards import is_json_dict
from app.core.utils.shared_future import _await_task_deferring_cancellation, wait_on_shared_future

type JsonPayload = Mapping[str, JsonValue] | ResponseFailedEvent

# The SSE spec delimits lines only by CR, LF, or CRLF. str.splitlines() also
# breaks on other Unicode boundaries (VT, FF, FS/GS/RS, NEL, U+2028, U+2029),
# and U+2028/U+2029 are valid *unescaped* inside JSON strings, so splitting on
# them would corrupt a data: payload that legitimately contains one.
_SSE_LINE_BOUNDARY = re.compile(r"\r\n|\r|\n")

SSE_KEEPALIVE_FRAME = ": keepalive\n\n"
CODEX_KEEPALIVE_FRAME = 'event: codex.keepalive\ndata: {"type":"codex.keepalive"}\n\n'


def split_sse_lines(text: str) -> list[str]:
    """Split on CR, LF, or CRLF without splitting Unicode text."""
    return _SSE_LINE_BOUNDARY.split(text)


# The exact single-event shape ``format_sse_event`` emits (and the upstream
# Codex backend sends): a leading ``event: <type>`` line, one JSON-object
# ``data:`` line, LF-only framing, and a blank-line terminator. Blocks that
# match can expose their event type without a JSON parse and are safe to
# relay downstream byte-for-byte.
_CANONICAL_SSE_BLOCK = re.compile(r"\Aevent: ([^\r\n]+)\ndata: \{[^\r\n]*\n\n\Z")


def sse_event_type_from_block(event_block: str) -> str | None:
    """Cheaply extract the event type from a canonically framed SSE block.

    Returns the ``event:`` line's value only when the block matches the exact
    shape ``format_sse_event`` produces (see ``_CANONICAL_SSE_BLOCK``).
    Anything else — data-only blocks, multi-line data, CR/CRLF framing,
    comment or ``id:`` lines, non-object data payloads, or an ``event:`` field
    that appears after ``data:`` (legal SSE, but not canonical here) — returns
    ``None`` so callers fall back to a full parse.
    """
    match = _CANONICAL_SSE_BLOCK.match(event_block)
    if match is None:
        return None
    return match.group(1)


async def inject_sse_keepalives(
    source: AsyncIterator[str],
    interval_seconds: float,
    *,
    keepalive_frame: str = SSE_KEEPALIVE_FRAME,
    on_keepalive: Callable[[], None] | None = None,
) -> AsyncIterator[str]:
    """Wrap an SSE event iterator and emit comment heartbeats on idle gaps.

    Comment frames (lines starting with ``:``) are mandated by the SSE spec to
    be ignored by parsers, so they are safe to inject between event blocks.
    They keep the TCP path warm so half-open sockets surface as write errors
    instead of hanging forever, and let aggressive intermediaries see traffic.

    A non-positive ``interval_seconds`` disables injection entirely.
    """
    iterator = source.__aiter__()
    try:
        if interval_seconds <= 0:
            async for chunk in iterator:
                yield chunk
            return

        async def _next_chunk(it: AsyncIterator[str]) -> str:
            """Drive one source read in its independently owned task."""
            return await it.__anext__()

        pending: asyncio.Task[str] | None = None
        try:
            while True:
                if pending is None:
                    pending = asyncio.create_task(_next_chunk(iterator))
                idle_timer = asyncio.timeout(interval_seconds)
                try:
                    # Not ``wait_for(shield(pending))``: Python 3.14's shield
                    # leaks a done-callback onto ``pending`` at every keepalive
                    # timeout, so a quiet upstream accumulates callbacks (and
                    # O(n) remove scans) until the next chunk arrives.
                    async with idle_timer:
                        # Give the pull one turn before installing a proxy waiter.
                        # A buffered chunk can then use the done() fast path instead
                        # of falling behind the native reader by two callbacks per event.
                        await asyncio.sleep(0)
                        chunk = await wait_on_shared_future(pending)
                except asyncio.TimeoutError:
                    # A source timeout is terminal, not an idle heartbeat.
                    # Rewaiting on that failed task would never suspend and
                    # would flood the downstream while starving the event loop.
                    if not idle_timer.expired():
                        raise
                    if pending.done():
                        # Timer cancellation can win the waiter race even when
                        # the source has already settled. Honor that outcome.
                        try:
                            chunk = pending.result()
                        except StopAsyncIteration:
                            pending = None
                            break
                    else:
                        if on_keepalive is not None:
                            on_keepalive()
                        yield keepalive_frame
                        continue
                except StopAsyncIteration:
                    pending = None
                    break
                pending = None
                yield chunk
        finally:
            if pending is not None:
                # Cancellation can race a completed pull before its waiter attaches.
                if not pending.done():
                    pending.cancel()
                try:
                    # Not ``await pending``: a level-cancelled consumer scope
                    # re-cancels this task on every loop iteration, and a
                    # direct task await cascades each cancel into ``pending``
                    # and any cancellation-deferring wait beneath it (the
                    # startup-probe task), spinning the loop until that
                    # cleanup completes. The canonical helper shields this
                    # task and waits through a proxy future, so the chunk task
                    # sees only the explicit cancel above; it still settles
                    # before the outer finalizers close the iterator chain the
                    # chunk task is driving, and its eventual exception is
                    # retrieved here rather than logged as never retrieved.
                    await _await_task_deferring_cancellation(pending)
                except BaseException:
                    pass
    finally:
        aclose = getattr(iterator, "aclose", None)
        if aclose is not None:
            await aclose()
        elif iterator is not source:
            source_aclose = getattr(source, "aclose", None)
            if source_aclose is not None:
                await source_aclose()


def format_sse_event(payload: JsonPayload) -> str:
    data = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
    event_type = payload.get("type")
    if isinstance(event_type, str) and event_type:
        return f"event: {event_type}\ndata: {data}\n\n"
    return f"data: {data}\n\n"


def _is_single_line_json_object_text(text: str) -> bool:
    return text.startswith("{") and "\n" not in text and "\r" not in text


def format_sse_event_from_text(payload: Mapping[str, JsonValue], text: str) -> str:
    """Frame an already-serialized JSON object without re-dumping it.

    ``text`` MUST be a JSON serialization of ``payload`` (the upstream frame the
    payload was parsed from, or a compact re-dump of it). The result carries the
    same ``event:`` line ``format_sse_event(payload)`` would emit, but its
    ``data:`` line is ``text`` verbatim, so non-ASCII stays UTF-8 instead of
    being ``\\uXXXX``-escaped and the JSON is never re-serialized. Anything
    that would not produce a canonical single-line block (multi-line or
    whitespace-prefixed text) falls back to ``format_sse_event``.
    """
    if not _is_single_line_json_object_text(text):
        return format_sse_event(payload)
    event_type = payload.get("type")
    if isinstance(event_type, str) and event_type:
        return f"event: {event_type}\ndata: {text}\n\n"
    return f"data: {text}\n\n"


def format_sse_data(payload: Mapping[str, JsonValue]) -> str:
    data = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
    return f"data: {data}\n\n"


class ParsedSseBlock(str):
    """An SSE event block that carries its already-parsed ``data:`` payload.

    Behaves exactly like ``str`` (framing, encoding, comparison, ``startswith``);
    ``payload`` is what ``parse_sse_data_json`` returns for the same text, so a
    chain of stream stages parses each block once. The payload object is shared
    by every stage that receives the block: consumers MUST treat it as read-only
    and copy before mutating. Derived strings (``strip()``, concatenation) are
    plain ``str`` and take the full parse path again. ``is_local`` records a
    producer-generated block without changing its wire payload or retry markers.
    ``response_id_is_local`` also covers a local ID added to a real upstream event.
    ``failure_phase``/``failure_detail`` attribute a locally generated transport
    terminal (where and how the upstream exchange failed) for the request log.
    ``is_upstream_keepalive`` preserves excluded source identity across rewrites.
    """

    # ``__slots__`` is not supported on ``str`` subclasses; the instance dict
    # costs ~100-200 B per block, far less than a redundant JSON parse.
    payload: dict[str, JsonValue] | None
    is_local: bool
    response_id_is_local: bool
    failure_phase: str | None
    failure_detail: str | None
    _is_upstream_keepalive: bool

    def __new__(
        cls,
        block: str,
        payload: dict[str, JsonValue] | None,
        *,
        is_local: bool = False,
        response_id_is_local: bool = False,
        failure_phase: str | None = None,
        failure_detail: str | None = None,
        is_upstream_keepalive: bool = False,
    ) -> ParsedSseBlock:
        instance = super().__new__(cls, block)
        instance.payload = payload
        instance.is_local = is_local
        instance.response_id_is_local = response_id_is_local
        instance.failure_phase = failure_phase
        instance.failure_detail = failure_detail
        instance._is_upstream_keepalive = is_upstream_keepalive or (
            isinstance(block, ParsedSseBlock) and block.is_upstream_keepalive
        )
        return instance

    @property
    def is_upstream_keepalive(self) -> bool:
        return self._is_upstream_keepalive


def format_local_sse_event(
    payload: dict[str, JsonValue] | ResponseFailedEvent,
    *,
    failure_phase: str | None = None,
    failure_detail: str | None = None,
) -> ParsedSseBlock:
    """Frame a locally generated event with provenance confined to the carrier."""
    return ParsedSseBlock(
        format_sse_event(payload),
        cast(dict[str, JsonValue], payload),
        is_local=True,
        response_id_is_local=True,
        failure_phase=failure_phase,
        failure_detail=failure_detail,
    )


def sse_block_with_payload(event_block: str, payload: dict[str, JsonValue] | None) -> ParsedSseBlock:
    """Attach ``payload`` (the result of ``parse_sse_data_json(event_block)``) to the block."""
    if isinstance(event_block, ParsedSseBlock) and event_block.payload is payload:
        return event_block
    parsed = event_block if isinstance(event_block, ParsedSseBlock) else None
    return ParsedSseBlock(
        event_block,
        payload,
        is_local=parsed is not None and parsed.is_local,
        response_id_is_local=parsed is not None and parsed.response_id_is_local,
        failure_phase=parsed.failure_phase if parsed is not None else None,
        failure_detail=parsed.failure_detail if parsed is not None else None,
        is_upstream_keepalive=parsed is not None and parsed.is_upstream_keepalive,
    )


def parse_sse_data_json_text(text: str) -> dict[str, JsonValue] | None:
    """Parse one ``data:`` value as a JSON object.

    Equivalent to ``parse_sse_data_json(f"data: {text}\\n\\n")`` but skips SSE
    line parsing when ``text`` is a single-line JSON object. Other inputs
    (blank, ``[DONE]``, multi-line or whitespace-prefixed text) take the exact
    SSE field path so the ``None`` and line-joining semantics stay identical.
    """
    if _is_single_line_json_object_text(text):
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return None
        if is_json_dict(payload):
            return payload
        return None
    return parse_sse_data_json(f"data: {text}\n\n")


def parse_websocket_json_text(text: str) -> dict[str, JsonValue] | None:
    """Parse one websocket text frame as a JSON object.

    A websocket frame carries one whole JSON document, which may span several
    lines (upstream pretty-prints some error frames). Framing it as SSE with
    ``data: {text}`` would keep only the first line, so decode it directly.
    """
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return None
    if is_json_dict(payload):
        return payload
    return None


def parse_sse_data_json(event_block: str) -> dict[str, JsonValue] | None:
    if isinstance(event_block, ParsedSseBlock):
        return event_block.payload
    data = extract_sse_data(event_block)
    if data is None:
        return None
    try:
        payload = json.loads(data)
    except json.JSONDecodeError:
        return None
    if is_json_dict(payload):
        return payload
    return None


def extract_sse_event_type(event_block: str) -> str | None:
    """Read the effective event field using SSE line and field-value rules."""
    event_type = None
    for raw_line in split_sse_lines(event_block):
        field, value = parse_sse_field(raw_line)
        if field == "event":
            event_type = value
    return event_type


def extract_sse_data(event_block: str, *, include_done: bool = False) -> str | None:
    data_lines = _extract_sse_data_lines(event_block)
    if data_lines is None:
        return None
    data = "\n".join(data_lines)
    if not data.strip():
        return None
    if not include_done and data.strip() == "[DONE]":
        return None
    return data


def _extract_sse_data_lines(event_block: str) -> list[str] | None:
    data_lines: list[str] = []
    for raw_line in split_sse_lines(event_block):
        if not raw_line:
            continue
        if raw_line.startswith(":"):
            continue

        field, value = parse_sse_field(raw_line)
        if field == "data":
            data_lines.append(value)

    if not data_lines:
        return None
    return data_lines


_SSE_FIELD_NAMES = frozenset({"", "data", "event", "id", "retry"})


def frame_bare_json_error(event_block: str) -> str:
    """Frame a JSON error object that a provider wrote into its stream without a ``data:`` field.

    SSE ignores such lines, which would drop the only explanation of the failure
    (OmniRoute #23772). Any other block is returned unchanged.
    """
    if not event_block.lstrip().startswith("{") or extract_sse_data(event_block) is not None:
        return event_block
    lines = [line for line in split_sse_lines(event_block) if parse_sse_field(line)[0] not in _SSE_FIELD_NAMES]
    try:
        payload = json.loads("\n".join(lines))
    except json.JSONDecodeError:
        return event_block
    if not is_json_dict(payload):
        return event_block
    error = payload.get("error")
    if isinstance(error, str) and error.strip():
        error = {"message": error}
    if not is_json_dict(error) or not error:
        return event_block
    return format_sse_event({**payload, "type": "error", "error": error})


def parse_sse_field(line: str) -> tuple[str, str]:
    """Split an SSE field at the first colon and skip its optional space."""
    if ":" not in line:
        return line, ""
    field, value = line.split(":", 1)
    if value.startswith(" "):
        value = value[1:]
    return field, value
