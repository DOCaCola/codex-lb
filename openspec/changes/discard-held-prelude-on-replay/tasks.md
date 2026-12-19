## 1. Implementation

- [x] 1.1 Discard a held prelude in `_stage_websocket_request_state_for_replay` and in `_prepare_websocket_request_state_for_visible_output_replay`, without capturing a visible response id or arming prelude suppression.
- [x] 1.2 Record acceptance in `replays_accepted_lifecycle` and read it for the single re-send limit and for the transport-close account exclusion.
- [x] 1.3 Take the replay sequence watermark only from frames sent downstream.

## 2. Validation

- [x] 2.1 Unit tests: both staging paths discard a held prelude and keep the single re-send limit.
- [x] 2.2 Integration tests: a held prelude that includes `response.metadata` is replayed to completion, held sequenced capacity and transport-close replays expose only the replay, and a follow-up after a held replay stays an anchored delta.
- [x] 2.3 Existing visible-id replay tests run with the prelude already sent.
- [x] 2.4 Ruff, format, type check, both test suites, strict OpenSpec validation.
