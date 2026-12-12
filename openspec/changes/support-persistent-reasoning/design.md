## Context

Codex client (`codex-rs`): `ReasoningEffort::Persistent` serializes to `Custom("disabled")`
on the wire. The catalog field `persistent_turn_budget` arrived in 0.177 (#66740);
`Persistent` and `Custom(String)` exist in every client from 0.154 on, so older clients
parse a catalog that lists `persistent`, but they lack the harness that makes the mode
work. The client does not filter by `minimal_client_version`; OpenAI filters server-side
by the `client_version` query parameter, which every Codex catalog fetch sends.

Production catalog (2026-12-11): `gpt-6.3-astra` lists `persistent` with default `low`,
`model_messages.persistent_instructions` and `persistent_turn_budget`
(`budget_seconds` 86400, `refresh_interval_seconds` 43200).

## Decisions

**Advertise as a gated mode.** Follows CLIProxyAPI #9023: Persistent is offered only
when the model declares it, the client is 0.177 or newer, and the entry carries the
instructions and a positive budget; it is never the default. opencodex #9561 gates on
the observed client runtime too. Without `client_version` (generic callers of
`/backend-api/codex/models`) the mode is not offered.

**No request-side rejection.** A literal `persistent`, or `disabled` on a model
without the mode, is rejected by OpenAI with an explicit 400. Duplicating that check in
codex-lb would add a second source of truth for upstream validation without changing
the outcome.

**The label never reaches the wire.** `_codex_lb_client_reasoning_effort` is forwarded
to model sources, so it stays the raw client value. codex-lb maps `disabled` to
`persistent` only at policy comparison points and in request logs. No
`persistent` → `disabled` wire alias is added: the Codex client never sends the label.

**Harness-less surfaces exclude the mode.** An enforced key effort, an automation or a
compaction-route effort would send the mode without the client's instructions and
budget, so these vocabularies stay separate from the catalog list.

**Compaction keeps the coding model when the target lacks the mode.** A route without
its own effort would carry `disabled` to a model that rejects it; the route is skipped
for that request and logged with `reason=persistent_unsupported`.

## Known gaps (not in this change)

- Mid-conversation `configuration_update` items are not resolved for policy or logs
  (planned `track-reasoning-effort-updates`; CLIProxyAPI `f5452296`, sub2api #9376).
- codex-lb ignores `minimal_client_version` for every model, so older clients see
  models newer than they support. Persistent's own gate does not depend on it.
