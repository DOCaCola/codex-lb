## 1. Helper

- [x] 1.1 Add the optional `account_id` request field and the `http_account_pools_v1` capability.
- [x] 1.2 Key the native HTTP client pool by account.
- [x] 1.3 Load the native trust roots once at helper start and share them across HTTP clients and WebSocket TLS.

## 2. Control plane

- [x] 2.1 Require `http_account_pools_v1` and send `account_id` with every native HTTP request.
- [x] 2.2 Record the account on resolved upstream routes; pass the selected account on the direct streaming,
  compaction, WebSocket relay, usage and model-discovery paths.

## 3. Verification

- [x] 3.1 Rust pool-partition test; Python tests for the wire field and for routed and direct propagation; h2 mock
  shows a connection fault on one account leaves the other account's streams intact.
- [x] 3.2 Native integration tests pass on macOS: refused-proxy tests use a closed port instead of a bound,
  non-listening socket, and the shared-helper test decodes the compressed request bodies it records.
