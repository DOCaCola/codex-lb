## Why

Codex can record which tools a step ran in the metadata of the tool result:
`executed_tool_calls`, `tool_calls_complete` and `cell_id`. Two Codex features
write these fields. Both are off by default, but real sessions have sent them. The
replay check did not know the fields, so one such result kept the whole
conversation on its account, and an exhausted account left the client with
`previous_response_owner_unavailable`.

Tool-search results can carry the same fields. The check did not know the item IDs
Codex gives tool-search items either, so any history with one was refused.

## What Changes

- For `reasoning.context = "all_turns"` requests, replay classification reads the
  three fields as Codex's own labels. The labels stay in the dispatched body.
- A recorded call may contain only its name and arguments. A record that also
  carries a connector's result still keeps the conversation on its account.
- Codex's `tsc_` and `tso_` item IDs are recognized on tool-search items.

## Impact

- `app/modules/proxy/replay_safety.py`.
- Which conversations may change account; no request body changes.
