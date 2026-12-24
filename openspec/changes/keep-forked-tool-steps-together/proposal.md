## Why

A Codex subagent forked while its parent on Claude Opus 5.6 was running three parallel tool calls failed with HTTP 400 "`tool_use` ids were found without `tool_result` blocks immediately after". Codex gives the fork the parent's history, inserts a placeholder result directly after each call that has none, and keeps an already recorded result after the later calls. The Responses API accepts that order. The translator sent the first result it met as a user turn, which split the step and left another call without its result in the next turn.

OmniRoute and sub2api move each result next to its call. CLIProxyAPI and opencodex insert a placeholder and turn the late result into text.

## What Changes

- Assistant items recorded while a tool call is open stay in that call's step, and the step's results are sent together after the last one arrives (Claude and Antigravity). Every real result is kept.
- Held user input no longer fails when another item of the same step follows it.
- Antigravity sends a step's results before a task input or unrelated output that follows them.

## Impact

- Backend: Claude and Antigravity Responses projection.
- No change to native Messages or retained history.
