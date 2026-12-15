# Claude gzip request bodies

## Why

Claude Code gzips every request body of 4096 characters or more that it sends to `api.anthropic.com`: on by
default since 2.1.316, the oldest build we advertise. 2.1.282 gated the same path behind a rollout flag. We
decode the client's gzip on ingress and send plaintext upstream, so our wire image differs from the advertised
client, and large Claude prompts upload about four times the bytes (CLIProxyAPI issue #9063, 57bf181).

## What Changes

- Messages and count_tokens bodies are serialized like `JSON.stringify` and, from 4096 characters, sent with
  `Content-Encoding: gzip` at zlib's default level. Native signed bodies keep their original bytes and are
  compressed as they are.
- As in Claude Code, a gzip body rejected by a non-Anthropic intermediary (400/403/415 without a `req_`
  request ID or `cf-ray`), or by Anthropic as invalid JSON, is re-sent uncompressed once. Compression then
  stays off for the rest of the process. Each fallback is logged as a warning.
- Claude error responses keep `cf-ray`, which that classification needs.
