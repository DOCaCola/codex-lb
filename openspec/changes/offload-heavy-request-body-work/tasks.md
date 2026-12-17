## 1. Implementation

- [x] 1.1 Decode and encode JSON arrays per element in `app/core/utils/encoded_json.py`.
- [x] 1.2 Add `body_work` and prepare heavy WebSocket turns and their replay bodies in a worker thread.
- [x] 1.3 Carry the serialized size of the materialized history through request and continuity state.
- [x] 1.4 Parse and validate the WebSocket-to-HTTP frame in a worker thread.
- [x] 1.5 Process replay-store records per history item and bound the resident copy.
- [x] 1.6 Measure the create frame without encoding it, add the `data:` URL fast path, reuse the stamped frame.
- [x] 1.7 Release the reservation when a heavy preparation is cancelled.

## 2. Validation

- [x] 2.1 Unit tests: per-element encoding equals the single-pass encoding, per-element decoding equals `json.loads`.
- [x] 2.2 Unit tests: heavy and inline preparation produce the same frame and replay body, on the expected thread.
- [x] 2.3 Unit tests: cancellation during either heavy step releases the reservation.
- [x] 2.4 Unit tests: replay-store file bytes are unchanged, `data:` URL fast path, HTTP frame parsing.
- [x] 2.5 Ruff, format, type check, unit and WebSocket integration suites, strict OpenSpec validation.
