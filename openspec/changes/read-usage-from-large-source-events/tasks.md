## 1. Implementation

- [x] 1.1 Extract `SseEventFramer` from the source relay's reassembly; the relay uses it.
- [x] 1.2 `SourceStreamUsageParser` frames with `SseEventFramer` and drops the 1 MiB truncation.
- [x] 1.3 Map an oversized source event to `502 stream_event_too_large` in `_source_stream_body`.
- [x] 1.4 Withheld cap counts complete bookkeeping frames; bound the pooled bootstrap read with it.

## 2. Validation

- [x] 2.1 Framer unit tests: separators, split CRLF, BOM, blank events, exact limit, overflow, EOF tail.
- [x] 2.2 Parser tests: chunked completed and incomplete terminals over 1 MiB keep usage; overflow raises.
- [x] 2.3 Stream body tests: large terminal runs the hook first; oversize fails with `stream_event_too_large`; withheld cap ignores a frame in progress; bootstrap cap.
- [x] 2.4 Integration: usage of a chunked terminal over 1 MiB is settled and logged with its cost.
