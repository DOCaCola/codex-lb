## Why

Codex Desktop asks for detailed reasoning summaries, so Opus and Fable requests use `display: "summarized"`. Claude's
progress updates, the short notes it writes before a tool call, then arrive as ordinary `thinking` blocks and were
delivered as reasoning items, where the user does not see them. Each block's signature states whether it is reasoning
or such a note.

## What Changes

- Under `summarized`, a `thinking` block whose signature states `narration` is delivered as commentary, as it already
  is under `updates`. Its reasoning item stays, with an empty summary and the signed block for replay.
- A block whose kind cannot be read stays reasoning, and the response logs a warning.
- The stop diagnostic counts thinking blocks per kind.

The upstream request, native Messages and Chat Completions output are unchanged.

## Impact

- Affected specs: `claude-accounts`
- Affected code: translated Claude response projection
- The signature arrives after the block's text, so an update can show as reasoning until its block completes.
