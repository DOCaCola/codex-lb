## Why

The native egress helper cached one HTTP client per proxy, connect timeout and decode policy. Every account's HTTP
turns were therefore multiplexed onto one HTTP/2 connection to chatgpt.com, so a single connection fault (a GOAWAY, a
reset, an idle cut) ended the in-flight streams of every account at once. Upstream issue Soju06/codex-lb#2471 reports
exactly this; a local h2 mock reproduced it: six streams from two accounts shared one connection and all died together
when it dropped. The Codex client runs one account per process, so its connections never carry another account's
traffic.

## What Changes

- Native HTTP requests carry the codex-lb account they act for in a new optional `account_id` field. The helper keys its
  client pool by that account, so different accounts never share an upstream connection. Requests made for no account,
  such as an OAuth code exchange, share one accountless pool entry.
- The helper advertises `http_account_pools_v1`; the Python adapter requires it before dispatch.
- Resolved upstream proxy routes record the account they were resolved for, so routed requests reach the helper with
  their account. Direct streaming, compaction, the WebSocket-to-HTTP relay, usage queries and model discovery pass the
  selected account explicitly.
- The helper loads the platform trust roots once at process start and builds every HTTP client and WebSocket TLS
  configuration from that shared store. Loading them took about 95 ms per client build on macOS; per-account pools
  would have paid that inside the request deadline of each account's first request.

No retry is added before response headers, and HTTP/2 keepalive pings stay off: the Codex client enables neither for
these requests.

## Impact

- Spec: `outbound-http-clients`.
- Code: `crates/codex-lb-protocol`, `crates/codex-lb-egress`, `app/core/clients/native_egress.py`,
  `app/core/upstream_proxy`, and the native call sites in `codex.py`, `proxy.py`, `proxy_websocket.py`, `usage.py`
  and `model_fetcher.py`.
- The Python adapter and the helper ship together; an older helper fails the capability check before dispatch.
