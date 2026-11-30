## 1. Failover

- [x] 1.1 Read pooled Responses streams past bookkeeping frames and raise an in-stream account refusal for a billing or
  rate-limit error before content.
- [x] 1.2 Treat an in-stream account refusal as the account's HTTP 429 in the pool failover loop.
- [x] 1.3 Fail image requests over on HTTP 402.

## 2. Verification

- [x] 2.1 Integration tests: refusal before output fails over and cools the account down; refusal after output and a
  server error before output are relayed; an image 402 fails over.
- [x] 2.2 Ruff, ty and the test suite pass; strict OpenSpec validation passes.
