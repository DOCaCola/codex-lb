# Accept agent-message follow-ups in same-owner bridge proofs

## Why

Codex can append a subagent's `agent_message` to a turn whose tool loop has
already settled. When the HTTP bridge must open a replacement upstream socket,
the client resends its complete history. The durable same-owner context proof
rejected the `agent_message` suffix, so a stale client-supplied anchor could not
be retired and the turn failed (upstream Soju06/codex-lb #2582, fix PR #2581).

## What Changes

- Recognize well-formed agent messages as fresh input in the same-owner durable
  context proof, after retained assistant output or a tool suffix that exactly
  settles the durable call manifest.
- Keep a proved same-owner full resend on its durable owner: neither fresh
  bridge selection nor owner retirement may move it to another account.
- Account-neutral replay still rejects agent messages; their content is not
  portable between accounts.

## Impact

- Affected spec: `responses-api-compat`.
- Affected code: replay-safety helpers and HTTP bridge context classification.
- No settings, schema or client wire-format changes.
