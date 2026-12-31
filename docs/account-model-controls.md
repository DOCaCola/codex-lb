# Account model availability

Specification: [account model controls](../openspec/specs/account-model-controls/spec.md).
Details: [routing and continuity semantics](../openspec/specs/account-model-controls/context.md).

Each account detail has **All models** and a **Models** selection dialog. Codex
defaults to All; Claude and OpenRouter default to selected models. Switching
modes retains your saved choices. In All mode, newly discovered eligible
conversation models become available automatically. Upstream and client-key
permissions still apply.

For Codex, switch All off and choose native models in **Models** to restrict an
account. Selecting none disables its conversation models. Existing connections
cannot bypass the restriction, and upstream-owned conversations do not silently
move to another account. Native image routing remains unchanged. OpenRouter image
models are separately selected in **Image models**, regardless of All mode.

## Turbo mode

Enable **Turbo** in a Codex account's settings to request Fast on eligible
models. With Ultrafast enabled, the proxy requests Ultrafast when the account
offers it for that model and Fast when available otherwise. An enforced API key
tier takes precedence. Prohibiting Fast globally ends Turbo for all accounts.

Turbo also ends when a usage reading shows that the account's weekly quota ran
out, so it never moves on to credits by itself. This applies with auto-off
disabled too. If the account has credits it may spend, Turbo can be enabled again
right away and then spends them at the faster tier's rate. Otherwise it is
unavailable until the weekly quota resets. A used-up 5h window does not end it.

Enabling, changing or cancelling Turbo applies to the next request, including
Persistent turns. A response already in progress keeps its original tier.
Existing WebSockets and HTTP bridge connections keep the same account, prompt
cache key and valid previous response ID. The proxy updates the request body
without reconnecting or replaying history. New connections also carry the
updated routing hint. Other replicas pick up changes when their routing cache
refreshes. The upstream controls scheduling and cache hits.

With auto-off enabled, a detected weekly reset ends Turbo, including an early
reset or a redeemed reset. See the [Turbo specification](../openspec/specs/account-turbo-mode/spec.md).
