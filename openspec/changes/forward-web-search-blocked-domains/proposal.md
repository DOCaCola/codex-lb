## Why

Anthropic web search accepts `blocked_domains`. Our Messages translation
forwarded only `allowed_domains`, so a client's block list silently had no effect
on OpenAI models (sub2api #9803). OpenAI documents `filters.blocked_domains` for
its hosted web search, and OmniRoute already sends it.

## What Changes

- Translated web search carries `blocked_domains` in `filters` next to
  `allowed_domains`. Empty lists are omitted, because they filter nothing.
- A block list does not tie a conversation to one account: the replay check
  accepts it under the same rules as an allow list.

## Impact

- `app/core/messages/translate.py`, `app/modules/proxy/replay_safety.py`.
- Tests: `tests/unit/test_messages_translation.py`, `tests/unit/test_replay_safety.py`.
- Antigravity search supports only allow lists, so a block list sent to an
  Antigravity model now fails with its existing explicit 400 instead of being
  ignored.
