## Why

GPT-6.3 Astra offers Persistent mode: a long-running effort level the Codex client
drives with its own harness (persistent instructions, a renewable turn budget and
local clock tools). The upstream catalog lists it as the effort `persistent`; the
client sends it on the wire as `reasoning.effort: "disabled"`.

codex-lb drops `persistent` from the Codex catalog, so no client can select the
mode. Every policy surface also compares the raw wire value: API keys and account
restrictions cannot name the mode, an account restriction that lists it cannot
even be saved, request logs show `disabled`, and a compaction route either keeps
an effort its target model rejects or can be configured with the label itself.

## What Changes

- The Codex catalog advertises `persistent` for a model only when upstream lists it,
  the requesting Codex client is 0.177.0 or newer (the release that added the
  harness), and the entry carries non-empty `persistent_instructions` and a positive
  `persistent_turn_budget.budget_seconds`. Persistent is never the default level.
- Persistent is named once: operator label `persistent`, wire value `disabled`, valid
  for models whose catalog lists it. The wire value is never rewritten; codex-lb maps
  it to the label only where operators read or configure policy.
- API-key allowlists and account reasoning restrictions accept `persistent` and match
  it against wire `disabled` on supporting models. Enforced key efforts, automations
  and compaction-route efforts do not offer it: they have no client harness.
- Request logs record `persistent` as the effort and `disabled` as the upstream effort.
- A compaction route without its own effort is skipped for a Persistent request when
  the compaction model does not offer Persistent.

## Impact

- Affected specs: `model-catalog-compat`, `api-keys`, `account-model-controls`,
  `responses-api-compat`.
- Code: Codex catalog builder and routes, API-key and account effort vocabularies,
  request policy, account eligibility, request logging, compaction routes, dashboard
  API-key forms and translations.
- No request rewriting and no new request-side rejection (see `design.md`).
- Mid-conversation `configuration_update` items remain unresolved: policies still read
  the top-level effort, as for every other effort. A separate change will cover them.
