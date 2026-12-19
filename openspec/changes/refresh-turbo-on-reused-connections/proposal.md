## Why

Open connections can keep using a stale account snapshot after Turbo is enabled or cancelled. This affects cost and speed throughout a long conversation.

## What Changes

Publish the committed Turbo setting through the existing account routing cache and read it during per-request tier selection.

## Impact

Codex account routing and accounting on reused connections. No database or API schema changes.
