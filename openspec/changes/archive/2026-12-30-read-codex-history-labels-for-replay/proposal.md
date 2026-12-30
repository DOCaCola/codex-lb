## Why

Codex resends its own history with labels it wrote itself: which part of Codex
wrote a message, the parent turn, a changed reasoning effort, and empty answer
annotations. The replay check did not know these labels and took them for state
owned by one account. Such a conversation could not move when its account ran
out of quota, and the client got `previous_response_owner_unavailable`. Upstream
PR #2875 fixes the same defect.

## What Changes

- For `reasoning.context = "all_turns"` requests, replay classification reads the
  history without Codex's own labels. The labels stay in the dispatched body.
- Developer messages that Codex adds between settled steps no longer hide the
  answers before them.
- An empty text part in a tool output no longer prevents replay, for any client.
- An item with a label Codex did not write is refused by the ordinary checks,
  which name the reason. The generic `codex_context` refusal is gone.

## Impact

- `app/modules/proxy/replay_safety.py` and its HTTP bridge, WebSocket and
  streaming-retry callers; `app/core/openai/requests.py`.
- Encrypted content, file references and stored-response references still keep a
  conversation on its account.
