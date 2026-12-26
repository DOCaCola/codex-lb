## 1. Implementation

- [x] 1.1 Surface a startup `rate_limit_error` as 429, projected for Responses clients like an HTTP 429
- [x] 1.2 Treat an empty `message_start` as metadata regardless of its output usage
- [x] 1.3 Ignore the representative claim and aggregate reset while the unified quota is allowed
- [x] 1.4 Release a held `message_start` at the startup bounds instead of failing the stream

## 2. Verification

- [x] 2.1 Integration coverage of the startup boundary, account failover, cooldown and pool exhaustion on Messages and Responses
- [x] 2.2 Archive after deployment
