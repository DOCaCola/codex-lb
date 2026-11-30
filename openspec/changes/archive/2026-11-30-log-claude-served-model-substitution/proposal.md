## Why

Anthropic names the model that actually answered in every response's `message_start` event. We discard it, so if Anthropic ever served a request with a different model than the one we sent, nothing would show it. agent-lb added this check in `554f733` to catch silent downgrades. Our translated path already logs the stop reason and refusal category at `claude_message_stop`; the served model is the missing piece, on both the translated and native paths.

## What Changes

- At stream start-up, the gateway compares the model in Anthropic's `message_start` with the model it sent. A real difference is logged as one `claude_served_model_substituted` warning per upstream response, with the account, conversation and both model names.
- A dated snapshot answering an undated or `-latest` request is how Anthropic resolves aliases and is not reported, following agent-lb's rule.
- Nothing changes for clients, request logs or the database.

## Impact

- Specs: `claude-accounts`.
- Code: `app/modules/claude/capabilities.py`, `app/modules/claude/transport.py`.
