# Tasks

- [x] Encode Claude request bodies like Claude Code: compact JSON, gzip from 4096 characters (`wire.py`).
- [x] Send both the streaming and the native path through the encoder, with Claude Code's uncompressed resend.
- [x] Keep `cf-ray` on Claude error and response headers.
- [x] Unit and integration tests: threshold, signed bytes, resend classification, process latch.
