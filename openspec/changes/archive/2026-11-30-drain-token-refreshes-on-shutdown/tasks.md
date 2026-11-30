## 1. Shutdown drain

- [x] 1.1 Drain dispatched Codex and Claude token refreshes with the detached control-plane work.
- [x] 1.2 Refuse new refresh exchanges after control-plane admission closes, keeping joins to dispatched refreshes.

## 2. Compose

- [x] 2.1 Set `stop_grace_period: 65s` in both Compose files.

## 3. Verification

- [x] 3.1 Codex and Claude drain/refusal tests; shutdown, auth manager and Claude recovery suites pass; strict OpenSpec
  validation passes.
