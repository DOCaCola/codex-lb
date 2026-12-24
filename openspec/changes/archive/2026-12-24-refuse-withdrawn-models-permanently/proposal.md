# Refuse withdrawn models permanently

## Why

When OpenAI stops offering a model, the proxy answered requests for it with a retryable 503 `no_plan_support_for_model`. Codex resumes an old thread by first compacting with the thread's previous model. It retried that 503 up to 15 times with growing waits, so the thread looked stuck. Codex only falls back to the newly selected model after a permanent error.

## What Changes

- A request for a model that OpenAI's catalogs offer to no pooled account gets 404 `model_not_found` instead of 503.
- Request logs record it as the local code `model_not_offered`.
- Plan and service-tier mismatches, exhausted accounts and incomplete catalogs keep their retryable answers.

## Impact

- Affected spec: `account-routing`.
- The refusal is made before an account is selected, so it affects neither account health nor failover.
