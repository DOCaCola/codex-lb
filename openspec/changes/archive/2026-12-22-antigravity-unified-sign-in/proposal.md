## Why

Antigravity CLI 1.6.1 and newer sign in with a unified Google client (CLIProxyAPI #9245). A refresh token works only
with the client that issued it, and Cloud Code expects an account-track header with the unified client's tokens.

Two details also cost speed on Gemini (sub2api #9498): forbidding tool calls removed the tool declarations from the
prompt and with them the cached prefix, and every finished stream closed its connection instead of returning it.

## What Changes

- Sign in with the unified client, as CLI 1.6.2 does, and store the issuing client with each grant.
- Send the account-track header only with unified tokens.
- Keep tool declarations when tool calls are forbidden.
- Read a finished stream to its end, for at most two seconds, so its connection is reused.

## Impact

- Existing accounts keep the consumer client and need no new sign-in.
