## Why

Codex passes messages between its agents as `agent_message` input items. The
replay check refused every one of them, including plain text. A multi-agent
conversation therefore stayed on its account, and an exhausted account left the
client with `previous_response_owner_unavailable`.

Codex writes these items itself. A message made only of text names nothing an
account owns. All agent messages in the November and December sessions checked
for this change were plain text.

## What Changes

- An agent message whose parts are all plain text no longer prevents
  cross-account replay, and it counts as new input the way a user message does.
- An agent message with an encrypted part, or in a shape Codex does not write,
  still keeps the conversation on its account.
- The transcript rebuild recognizes a restated agent message.

## Impact

- `app/modules/proxy/replay_safety.py` and its HTTP bridge, WebSocket and
  streaming-retry callers.
- This narrows the owner pinning adopted from upstream PR #2581 to messages that
  carry encrypted content.
