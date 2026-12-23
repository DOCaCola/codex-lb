# Announce the tag of the served catalog

## Why

A Codex client keeps the `ETag` of its last `/models` download and compares it with the `x-models-etag` announced on each WebSocket turn. The proxy sent no `ETag` and forwarded upstream's tag, which describes upstream's catalog. The two never matched, so clients downloaded the whole catalog, now 1.3 MB, on almost every turn: 384 downloads for 390 requests in 15 minutes from one client.

## What Changes

- The Codex catalog response carries a weak `ETag` derived from its content.
- WebSocket turns announce that tag in place of upstream's. When it is not available, they announce none.

## Impact

- Clients download the catalog only when it changes. A change reaches a client that keeps sending turns within about a minute.
- Affected spec: `model-catalog-compat`.
