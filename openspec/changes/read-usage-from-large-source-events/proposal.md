## Why

A Responses terminal event (`response.completed` / `response.incomplete`) repeats the
whole response: its output, plus the request's instructions and tools. The model-source
usage parser framed the stream on its own with a 1 MiB cap and, past it, truncated the
event in progress. The truncated terminal never parsed, so its usage, terminal kind and
cost were lost while the client received the event intact through the relay, which
accepts events up to 16 MiB.

In production on 2026-12-13, OpenRouter GLM 5.3 Flash looped in its reasoning until it
hit its 131,072-token output limit. The request log row recorded success with no tokens
and no cost, and the API key's limits were not charged.

The references read usage from the same complete events they relay, bounded per event
well above 1 MiB (agent-lb 16 MiB, opencodex 32 MiB, CLIProxyAPI 50 MB, sub2api 500 MiB),
and fail explicitly when an event is too large, never by truncating it.

## What Changes

- One incremental SSE event framer (`SseEventFramer`), extracted from the source relay's
  reassembly, frames source bytes for both the relay and the usage parser under the same
  per-event limit (`MAX_SSE_EVENT_BYTES`).
- The usage parser classifies every complete event however large; it never truncates. An
  event past the limit fails the stream with `502 stream_event_too_large`.
- The withheld-bytes cap counts only complete bookkeeping frames, so a large first content
  frame is classified once complete instead of being refused. The pooled-account bootstrap
  read is bounded by the same cap.

## Impact

- Code: `app/core/clients/sse_framer.py` (new), `app/modules/model_sources/forwarding.py`,
  `app/modules/proxy/api.py`.
- Behavior: usage and cost of large source terminals are recorded; an oversized source
  event is reported as `stream_event_too_large` instead of being half-observed.
- Memory: unchanged bound. The parser holds at most the event in progress, which the relay
  already holds.
