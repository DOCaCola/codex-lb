## Why

OpenAI sometimes closes a direct WebSocket shortly after opening a reasoning or compaction item and before producing anything readable. The opener counted as output, so such a turn failed as `stream_incomplete` and the client had to retry it. The logs also did not say why a lost turn was not replayed.

## What Changes

- The pre-output hold also keeps an empty reasoning or compaction opener, so a transport loss or overload within the existing 40-second hold is replayed. An opener that was sent counts as output.
- A direct WebSocket request lost with its upstream transport logs why it was not replayed.

The hold deadline and the HTTP bridge are unchanged.

## Impact

- Affected specs: `responses-api-compat`
- Affected code: direct WebSocket relay and its replay helpers
- A turn's first frames can reach the client up to 40 seconds after `response.created` when upstream only opens a reasoning item.
