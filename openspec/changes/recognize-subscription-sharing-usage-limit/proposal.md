## Why

When a ChatGPT account spends its Subscription Sharing allowance, upstream
accepts the request with HTTP 200 and then ends the stream (or WebSocket turn)
with an error typed `invalid_request_error` under the code
`subscription_sharing_usage_limit_exceeded`, optionally carrying `resets_at`
and `resets_in_seconds` (CLIProxyAPI #8929, fix 4b6f627). The limit is
account-wide, like `usage_limit_reached`, but no gate knew the code: the turn
was surfaced to the client as a request error, the account stayed ACTIVE, and
the next request was handed straight back to it.

## What Changes

- One shared set of usage-limit codes (`usage_limit_reached`,
  `subscription_sharing_usage_limit_exceeded`) backs the usage-limit
  predicate, so the streaming retry and health gates, the WebSocket replay and
  health gates and the HTTP classifier treat the sharing limit as the account's
  spent usage limit: it moves the turn to another account before output, and
  benches the account until the reset upstream stated.
- A WebSocket turn replayed for it continues under `usage_limit_reached`, as
  the code-less form already does.
- Surfaced to a client, it maps to HTTP 429 (Anthropic `rate_limit_error` on
  the Messages front-end) instead of 400. The code and message are kept.
- Request-log status, automation account failover and limit warm-up count it
  with the other usage-limit codes.

## Impact

- Affected spec: `account-routing`.
- No configuration, schema or setting changes.
