## 1. Implementation

- [x] 1.1 Add `UPSTREAM_USAGE_LIMIT_CODES` and back the usage-limit predicate and rate-limit classification with it.
- [x] 1.2 Use it for client status mapping, recovery and fail-closed replay codes, request-log status, automations, limit warm-up and the Anthropic error mapping.

## 2. Validation

- [x] 2.1 Unit tests for classification, status mapping and the WebSocket replay code; integration test for the stream walk and the stated reset.
- [x] 2.2 Ruff, format, ty, backend suite and `openspec validate --strict`.
