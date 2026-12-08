## 1. Implementation

- [x] 1.1 Settle stream and WebSocket reservations with reported usage whatever the status.
- [x] 1.2 Settle model-source dispatch reservations with reported usage whatever the status; remove the relayed-failure special case.

## 2. Validation

- [x] 2.1 Tests for charged failures and interrupts, released failures without usage.
- [x] 2.2 Ruff, format, ty, full backend suite and `openspec validate --strict`.
