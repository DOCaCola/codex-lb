## 1. Refusal reason

- [x] 1.1 Return the first failed account-neutrality rule from the replay-safety check, without request content.
- [x] 1.2 Keep the per-request neutrality verdict cache holding the reason instead of a boolean.

## 2. Request log

- [x] 2.1 Record `<reason>; replay_refusal=<rule>` as `failure_detail` on WebSocket connect and stream owner-loss failures.
- [x] 2.2 Record the same on the HTTP stream owner-loss failures.

## 3. Verification

- [x] 3.1 Unit tests for representative refusal reasons, the detail format, and the WebSocket and HTTP paths.
- [x] 3.2 Ruff, ty and the proxy suites pass; strict OpenSpec validation passes.
