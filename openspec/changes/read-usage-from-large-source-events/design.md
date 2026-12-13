## Context

`_source_stream_body` feeds each raw source chunk to `SourceStreamUsageParser` before
yielding it. Downstream, the public wrapper reassembles events with
`_iter_source_sse_event_blocks` (16 MiB per event). The parser re-framed the same bytes
into a growing `str` with a 1 MiB cap. Its comment assumed that a frame carrying usage is
tiny, which a Responses terminal never is for a long answer.

## Decisions

- **One framer, one limit.** `SseEventFramer` holds the relay's framing rules (CR / LF /
  CRLF separators across chunks, leading BOM, CRLF residue) and the per-event bound.
  Parser and relay therefore agree on every event. Per-event UTF-8 decoding is exact
  because separators are ASCII.
- **Keep raw chunk relay.** `_source_stream_body` still yields the source's raw chunks.
  Re-framing there would change pass-through bytes and direct Chat's chunk delivery. The
  parser keeps only the event in progress, at most what the relay already holds.
- **Explicit oversize.** The parser runs before the relay sees a chunk, so it detects an
  oversized event first. `_source_stream_body` maps it to `ModelSourceForwardingError`
  `502 stream_event_too_large`, which settlement records as an error and the public
  wrapper serializes as an error event.
- **Withheld cap on complete frames.** The 2 MiB cap bounds complete bookkeeping frames
  held before the first content frame. The event in progress is bounded by the per-event
  limit instead, so a large content or terminal frame is classified when complete. The
  pooled bootstrap read applies the same cap.
- **Settlement unchanged.** A relayed `incomplete` terminal stays a success, as before.

## Out of scope

Native account SSE (`_iter_sse_events`), the HTTP bridge and OpenRouter tool-name
restoration have their own bounded framing with no truncation. Claude and Antigravity cap
native events at 8 MiB before the parser sees them.
