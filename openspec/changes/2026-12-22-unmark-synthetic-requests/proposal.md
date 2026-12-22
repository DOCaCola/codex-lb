## Why

Limit warm-ups and the cache probe sent `x-codex-lb-*` headers to OpenAI, and their request IDs and the quota
planner's carried codex-lb prefixes (upstream codex-lb #2866). Nothing upstream needs these internal names.

## What Changes

- Send limit warm-ups, cache probes and quota planner warm-ups without codex-lb headers, user agents or ID prefixes.

## Impact

- Local request logs still classify these requests by request kind and source.
