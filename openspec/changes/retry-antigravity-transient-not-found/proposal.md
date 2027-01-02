## Why

Antigravity occasionally answers a healthy model with a generic 404, "Requested entity was not found." (CLIProxyAPI #9450). The gateway read it as a missing model: it blocked the model on that account for an hour and, with no other account, told the client the model does not exist.

## What Changes

- The generic answer, without a reason, is retried once on the same account and then on another account. It records no cooldown.
- If it persists, the client receives a retryable 503 instead of `model_not_found`.
- Recovery ends once every account was given up. Until now the last failure was handed back to the recovery loop, which excluded the same account again without end until the client disconnected. Verification, permission and missing-model failures were affected.

A 404 that names the model or carries a reason keeps the one-hour cooldown. CLIProxyAPI's escalating cooldown is not adopted: retries are already bounded per request.

## Impact

- Specs: `antigravity-accounts`
- Code: `app/modules/antigravity/classify.py`, `app/modules/antigravity/recovery.py`
