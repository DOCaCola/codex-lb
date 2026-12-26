## Why

Anthropic can answer a Messages request with 200, send `message_start` and pings, and then refuse it with a `rate_limit_error` event (CLIProxyAPI PR #8533). The gateway recognised only `overloaded_error` at that point, so a rate limit went to the client although another account could have served the request.

The startup check also ended at any `message_start` with positive output usage. Anthropic reports a few output tokens there before it generates anything: in 60 days, 39 production turns that ended before their first token had recorded 2 to 10. On such streams no refusal after `message_start` was recoverable, overload included.

## What Changes

- A `rate_limit_error` before generation surfaces as 429 and follows the existing quota cooldown and account failover.
- A `message_start` with empty content no longer counts as generation, whatever output usage it reports.
- Holding `message_start` cannot fail a working stream. Once it has arrived, the stream idle bound replaces the first-frame deadline, a full startup buffer releases the stream, and a broken stream keeps its in-stream error and usage.
- A refusal whose headers report the unified quota as allowed no longer takes its cooldown from the representative window. A 200 names the window closest to its limit even when nothing is exhausted, which would have cooled the model for up to a week after a momentary limit.

An empty content block still ends the startup check. CLIProxyAPI also holds empty text and thinking blocks, but Claude can think for minutes after opening one, which would run into the first-frame deadline.

## Impact

- Specs: `claude-accounts`. Archive after `recover-transient-claude-refusals`, which renames the modified requirement.
- Code: `app/modules/claude/transport.py`, `app/modules/claude/failover.py`.
