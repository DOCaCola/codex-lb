## Why

Some providers end a stream with a plain JSON error that has no `data:` field. SSE ignores such lines, so the client saw
a generic truncated stream instead of the reason (OmniRoute #23772).

Codex also ignores a stream `error` event unless it knows the code, and skips one without a type. Over WebSocket the
turn then waited for its idle timeout.

Codex sends scheduled runs and thread handoffs as a tool output without a call. Only the ChatGPT backend accepts that
(OmniRoute #23741). Claude and Antigravity requests already convert them; OpenRouter and OpenAI API requests did not.

## What Changes

- Read a plain JSON error in a source stream as an error event.
- Give native Codex clients every source stream error as `response.failed`.
- Send task input to OpenRouter and OpenAI API accounts as a user message.

## Impact

- User-defined OpenAI-compatible sources still receive task input unchanged.
