## Why

When Anthropic compacts a conversation on its own servers, it reports that pass only as a `compaction` entry of `usage.iterations`. The top-level counts leave it out, and an on-demand compaction reply has them all at zero, although Anthropic bills the sum over all iterations (sub2api #9928, OmniRoute #25699). Tokens and cost of such compactions, which Claude Code can request, were missing from request logs and API-key limits.

## What Changes

- Recorded usage of native Messages requests, streamed or not, includes the compaction passes.
- The response the client receives is unchanged.
- `message` iterations are already in the top-level counts and are not added again. `advisor_message` iterations run on another model at other prices and are left out.

## Impact

- Specs: `claude-accounts`
- Code: `app/modules/claude/responses.py`, `app/modules/claude/native.py`
- Cost applies the model's context-length price tier to the combined input, as it does for server-tool sampling rounds.
