## Why

Anthropic accepts `top_p: 0.99` while thinking is on, and some clients always send it. codex-lb rejected every `top_p`
(sub2api #9630).

T3 Code runs the stock Claude Code binary with its own entrypoint name. codex-lb treated it as a third-party client and
rewrote its requests (opencodex #10066).

## What Changes

- Accept `top_p: 0.99` with thinking on translated Claude requests.
- Recognise the `t3-code` entrypoint as native Claude Code.

## Impact

- Other sampling values with thinking are still rejected with a clear error.
