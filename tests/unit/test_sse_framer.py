from __future__ import annotations

import pytest

from app.core.clients.sse_framer import SseEventFramer
from app.core.clients.stream_errors import StreamEventTooLargeError

pytestmark = pytest.mark.unit


def test_framer_returns_complete_events_with_their_separators() -> None:
    framer = SseEventFramer()

    assert framer.feed(b"data: a\n\ndata: b\r\n\r\ndata: c\r\r") == [
        b"data: a\n\n",
        b"data: b\r\n\r\n",
        b"data: c\r\r",
    ]
    assert framer.pending_bytes == 0


def test_framer_reassembles_an_event_split_across_chunks() -> None:
    framer = SseEventFramer()

    assert framer.feed(b'data: {"x":') == []
    assert framer.pending_bytes == len(b'data: {"x":')
    assert framer.feed(b"1}\n\n") == [b'data: {"x":1}\n\n']


def test_framer_swallows_the_lf_of_a_crlf_whose_cr_closed_the_previous_chunk() -> None:
    framer = SseEventFramer()

    assert framer.feed(b"data: a\r\n\r") == [b"data: a\r\n\r"]
    assert framer.feed(b"\ndata: b\n\n") == [b"data: b\n\n"]


def test_framer_ignores_one_leading_bom_split_across_chunks() -> None:
    framer = SseEventFramer()

    assert framer.feed(b"\xef\xbb") == []
    assert framer.feed(b"\xbfdata: a\n\n") == [b"data: a\n\n"]


def test_framer_ignores_a_leading_bom_after_an_empty_chunk() -> None:
    framer = SseEventFramer()

    assert framer.feed(b"") == []
    assert framer.feed(b"\xef\xbb\xbfdata: a\n\n") == [b"data: a\n\n"]


def test_framer_skips_blank_events() -> None:
    framer = SseEventFramer()

    assert framer.feed(b"\n\ndata: a\n\n") == [b"data: a\n\n"]


def test_framer_accepts_an_event_of_exactly_the_limit() -> None:
    event = b"data: " + b"x" * 10 + b"\n\n"
    framer = SseEventFramer(len(event))

    assert framer.feed(event) == [event]


def test_framer_rejects_a_complete_event_past_the_limit() -> None:
    event = b"data: " + b"x" * 10 + b"\n\n"
    framer = SseEventFramer(len(event) - 1)

    with pytest.raises(StreamEventTooLargeError) as excinfo:
        framer.feed(event)

    assert excinfo.value.limit_bytes == len(event) - 1


def test_framer_rejects_an_event_in_progress_past_the_limit() -> None:
    framer = SseEventFramer(16)

    assert framer.feed(b"data: " + b"x" * 10) == []
    with pytest.raises(StreamEventTooLargeError):
        framer.feed(b"x")


def test_framer_finish_returns_the_unterminated_tail_once() -> None:
    framer = SseEventFramer()
    framer.feed(b"data: tail\n")

    assert framer.finish() == b"data: tail\n"
    assert framer.finish() is None
