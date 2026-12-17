"""Incremental, bounded SSE event framing over raw source bytes."""

from __future__ import annotations

from app.core.clients.proxy import _SSE_SEPARATOR_OVERLAP, MAX_SSE_EVENT_BYTES, _find_sse_separator
from app.core.clients.stream_errors import StreamEventTooLargeError


class SseEventFramer:
    """Split chunked SSE bytes into complete event blocks, each bounded by ``max_event_bytes``.

    Detects LF, CRLF and CR-only blank-line separators without rewriting the
    retained event's terminator bytes, so unmodified pass-through stays
    byte-identical. Ignores one optional leading UTF-8 BOM, and swallows the
    LF residue of a CRLF separator whose CR arrived at the end of the prior
    chunk (CR-only dispatch must not wait for the disambiguating byte). An
    event, complete or still in progress, that exceeds the bound raises
    ``StreamEventTooLargeError``: it is never truncated or dropped.
    """

    def __init__(self, max_event_bytes: int = MAX_SSE_EVENT_BYTES) -> None:
        self._limit = max_event_bytes
        self._buffer = bytearray()
        self._scanned = 0
        self._bom_pending = True
        self._swallow_lf = False

    @property
    def pending_bytes(self) -> int:
        """Bytes of the event still in progress (fed, but not yet returned as a complete event)."""

        return len(self._buffer)

    def feed(self, raw: bytes) -> list[bytes]:
        """The non-blank events ``raw`` completes, separators included, in stream order."""

        buffer = self._buffer
        buffer.extend(raw)
        if self._bom_pending:
            if len(buffer) >= 3:
                if buffer[:3] == b"\xef\xbb\xbf":
                    del buffer[:3]
                self._bom_pending = False
            elif b"\xef\xbb\xbf".startswith(buffer):
                # Nothing yet, or a partial possible BOM: wait for the disambiguating bytes.
                return []
            else:
                self._bom_pending = False
        if self._swallow_lf and buffer:
            self._swallow_lf = False
            if buffer[0] == 0x0A:
                # Residue of a CRLF ending whose CR closed the previous
                # chunk: the separator was already dispatched with the
                # bare CR, so this LF belongs to it, not the next event.
                del buffer[0]
        events: list[bytes] = []
        while True:
            separator = _find_sse_separator(buffer, max(0, self._scanned - _SSE_SEPARATOR_OVERLAP))
            if separator is None:
                self._scanned = len(buffer)
                if len(buffer) > self._limit:
                    raise StreamEventTooLargeError(len(buffer), self._limit)
                return events
            index, separator_len = separator
            event_end = index + separator_len
            event = bytes(buffer[:event_end])
            del buffer[:event_end]
            self._swallow_lf = event.endswith(b"\r") and not buffer
            self._scanned = 0
            if len(event) > self._limit:
                raise StreamEventTooLargeError(len(event), self._limit)
            if event.strip():
                events.append(event)

    def finish(self) -> bytes | None:
        """The unterminated final record at EOF, or ``None`` when nothing but whitespace remains. Idempotent."""

        tail = bytes(self._buffer)
        self._buffer.clear()
        self._scanned = 0
        if len(tail) > self._limit:
            raise StreamEventTooLargeError(len(tail), self._limit)
        return tail if tail.strip() else None
