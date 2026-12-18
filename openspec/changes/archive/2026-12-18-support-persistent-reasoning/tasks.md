## 1. Implementation

- [x] 1.1 Persistent vocabulary module: label, wire value, client version gate, harness check, operator mapping.
- [x] 1.2 Codex catalog: pass `client_version` from `/v1/models` and `/backend-api/codex/models`; advertise `persistent` only when gated; never as default.
- [x] 1.3 API keys: allowlist accepts `persistent`; enforced effort excludes it; policy compares the operator effort.
- [x] 1.4 Account restrictions accept `persistent` and match wire `disabled` on supporting models.
- [x] 1.5 Request logs record `persistent` with upstream effort `disabled`.
- [x] 1.6 Compaction routes: `persistent` is not a route effort; skip effort-less routes whose target lacks the mode.
- [x] 1.7 Dashboard: API-key effort lists and translations.

## 2. Validation

- [x] 2.1 Catalog tests for client version, harness and default gating.
- [x] 2.2 Unit tests for vocabulary, API-key policy, account eligibility, request logs and compaction routes.
- [x] 2.3 Frontend schema tests.
- [x] 2.4 Ruff, format, ty, relevant pytest suites, frontend tests and `openspec validate --strict`.
