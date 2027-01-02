## Why

When an OpenAI model refuses, Claude Code received the refusal as an ordinary finished answer (`end_turn`). A refusal in a message that had already streamed text was dropped entirely.

## What Changes

- Refusal text always reaches the client as a text block, after all other content, so it cannot interrupt an open tool call (opencodex #10687).
- A completed refusal stops with `refusal`. Function calls keep `tool_use` and the output limit keeps `max_tokens`.

## Impact

- Specs: `messages-api-compat`
- Code: `app/core/messages/stream.py`
