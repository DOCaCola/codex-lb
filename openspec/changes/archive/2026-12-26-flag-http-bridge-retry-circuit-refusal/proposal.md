## Why

After repeated eventless failures the HTTP bridge refuses new turns on a hard-affinity key with a 503 `upstream_request_timeout` and `Retry-After`. The refusal happens before the turn is enqueued or sent, but it was not recorded as a local pre-dispatch refusal. Its code is also a transport-failure code, so native Codex clients received an empty 200 stream instead of the error and its wait time (upstream codex-lb PR #2872, issue #2388).

`flag-http-bridge-stale-anchor-generation-refusal` left this site for its own review. The replay path decides on the pre-submit and cooldown-suppression attributes, and session replacement only on `upstream_unavailable`, so neither changes with the marker. The other cooldown refusals use `bridge_eventless_timeout`, which already reaches the client.

## What Changes

- The retry-circuit suppression at submit entry is recorded as a local pre-dispatch refusal. Status, code, message, `Retry-After` and replay attributes are unchanged.

## Impact

- Specs: `responses-api-compat`.
- Code: `app/modules/proxy/_service/http_bridge/request_submit.py`.
