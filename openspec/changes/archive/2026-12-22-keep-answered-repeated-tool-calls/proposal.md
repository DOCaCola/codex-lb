## Why

When a model ran the same shell, patch or terminal call twice, codex-lb removed the second call from the replayed
history and turned its result into assistant text. The model then saw a result that belonged to no call (agent-lb #39).

## What Changes

- Keep a repeated call in history when it has its own call ID and its own output.
- Keep filtering repeats without an output and repeats that reuse a call ID.

## Impact

- Suppression of repeated calls in a live response is unchanged.
