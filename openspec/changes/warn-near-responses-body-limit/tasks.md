## 1. Warning

- [x] 1.1 Warn at 80% of the configured Responses body limit instead of the WebSocket message ceiling.
- [x] 1.2 Log the warning at most once per request.

## 2. Verification

- [x] 2.1 Unit tests: a body past the WebSocket ceiling but far below the limit does not warn; repeated checks of a
  near-limit request warn once and name the limit.
- [x] 2.2 Ruff and the proxy suites pass; strict OpenSpec validation passes.
