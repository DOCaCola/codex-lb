## Why

codex-lb warned "Large response.create prepared" whenever a Responses request passed 12 MB, 80% of the 15 MB
upstream WebSocket message ceiling. Frames beyond that ceiling now switch to HTTP, so it no longer refuses anything;
the configured Responses body limit (256 MB in production) is the only bound that rejects a request. The warning also
fired once per preparation stage, because each stage size-checks its own copy of the request. On 2026-11-28 it logged
317 lines for 143 requests in 14 hours, all of which succeeded, and buried the warnings that need attention.

## What Changes

- The Responses size check warns when a request exceeds 80% of the configured body limit, the bound that actually
  refuses it, and names that limit.
- The warning is logged at most once per request, however many preparation stages re-check the request.
- The WebSocket-ceiling warning on the path that sends a request upstream only over WebSocket is unchanged; there
  the ceiling still refuses the request.

## Impact

- Spec: `http-ingress-limits`.
- Code: `app/modules/proxy/_service/response_create.py`, `app/modules/proxy/_service/support.py`.
