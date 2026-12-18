## 1. Implementation

- [x] 1.1 Return the account's recorded limit, the largest recorded limit of any account, or no limit from the registry's dial budget, and drop its default argument.
- [x] 1.2 Dial in `connect_responses_websocket` and in `ResponsesTransport.send_text` when no limit is known.
- [x] 1.3 Answer the service-level HTTP prediction from the same dial limit.

## 2. Validation

- [x] 2.1 Registry tests: no record, shared limit, largest of several, own limit first, discard by a handshake without a limit.
- [x] 2.2 Transport tests: first turn with no record dials and follows the handshake, an account without a limit dials under another account's and records its own, an undialed connection without a known limit dials.
- [x] 2.3 Service tests updated for the dial decision of an account without a record.
- [x] 2.4 Ruff, format, type check, both test suites, strict OpenSpec validation.
