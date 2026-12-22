## Why

A request that carried `stream_options` counted as bound to its account, so a conversation could not move when that
account ran out of quota. The options only control how output is delivered.

The Codex backend rejects `max_tool_calls` with HTTP 400 (sub2api #9622).

## What Changes

- Treat the known delivery options as portable when deciding whether a request can move.
- Leave `max_tool_calls` out of Codex backend requests.

## Impact

- Unknown stream options still keep the request on its account.
- Model sources still receive `max_tool_calls`.
