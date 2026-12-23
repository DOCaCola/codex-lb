## Why

Codex desktop runs composer predictions in a temporary fork of the chat, which re-sends the chat's history. New
threads start on the account their process first used, so once a chat has moved, its predictions go to an account
without its prompt cache. Between November 6 and December 16, predictions on the chat's own account were 89% cached,
against 31% on another account.

The request log labels predictions, compactions and other request types, but can't be filtered by them.

## What Changes

- Start a forked Codex thread on the account its source thread uses now, when that account can take the request.
- Add a request-type filter to the request log, its options endpoint and the Logs page.
- Index request logs by request type and time.

## Impact

- Applies to every fork that declares its source thread and shares its process session, not only predictions.
  Subagents are unaffected, because Codex declares a parent for them instead.
- Adds one index on `request_logs`, built concurrently on PostgreSQL.
