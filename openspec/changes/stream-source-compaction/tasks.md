## 1. Implementation

- [x] 1.1 Stream the source summarization turn and collect its terminal response for the checkpoint.
- [x] 1.2 Keep streamed compaction answers alive with the client's keepalive frame; relay source failures.
- [x] 1.3 Collect the compact endpoint's JSON envelope from the stream under the disconnect watch.
- [x] 1.4 Require streaming-capable sources for compaction selection.
- [x] 1.5 Send pending `codex.keepalive` from the WebSocket source relay until the stream is returned.

## 2. Validation

- [x] 2.1 Tests: streamed upstream request, keepalives during a slow summary (HTTP and WebSocket), relayed failure, invalid summary, compact endpoint envelope, disconnect cancels the source stream.
- [x] 2.2 Ruff, format, ty on touched code, full backend suite (17,630 passed) and `openspec validate --strict`.
