## Why

OpenAI and Anthropic rotate the refresh token on every refresh and invalidate the old one. Codex and Claude refreshes
run as detached tasks that shutdown never waited for, so a restart between the token exchange and the database write
lost the new token: a Codex account was left holding a consumed token, and a Claude account kept its refresh intent and
stayed unroutable as "uncertain". Either way the account needed a new sign-in. The shipped Compose files also used
Docker's default 10-second stop timeout, which force-kills the process well inside the 30-second application drain.
CLIProxyAPI fixed the same loss in `32c0c45` (issue #8543) by waiting for in-flight refresh saves during shutdown.

## What Changes

- Shutdown drains dispatched Codex and Claude token refreshes together with the other detached control-plane work,
  before schedulers stop and the database engines close.
- Once control-plane admission closes, no new refresh exchange starts. Codex refuses with the transient, unpenalized
  `refresh_claim_timeout`; Claude with a 503 `claude_refresh_deferred`. Callers already waiting on a dispatched
  refresh still receive its result.
- Both Compose files set `stop_grace_period: 65s`, covering the default drain, the launcher's 25-second cleanup bound
  and process exit.

Antigravity is unaffected: Google keeps the refresh token, so an interrupted refresh only repeats.

## Impact

- Spec: `graceful-shutdown`.
- Code: `app/main.py`, `app/modules/accounts/auth_manager.py`, `app/modules/claude/auth.py`, `docker-compose.yml`,
  `docker-compose.prod.yml`.
- Deployments using their own Compose file need the same `stop_grace_period`.
