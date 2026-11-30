## Why

An OpenAI API-key account can accept a streamed Responses request with HTTP 200 and then refuse it in the stream, after
`response.created` and `response.in_progress`, with a billing error such as `credit_balance_exhausted` (CLIProxyAPI
#8527). The pool fails over only on HTTP 401, 402 and 429, so this refusal reached the client although nothing had been
generated and another account of the pool could serve the request. The image path also skipped failover on HTTP 402.

## What Changes

- For pooled accounts (OpenAI API key, OpenRouter), the stream is read past its bookkeeping frames before the client
  receives a response. A billing or rate-limit error before the first content frame is an in-stream account refusal:
  the account is cooled down as after an HTTP 429 (billing until its credit renews) and the request moves to the next
  account. Any other first frame is relayed with the frames already read.
- An error after content, or one that is not an account refusal, is relayed unchanged.
- The image path fails over on HTTP 402 like the Responses path.

## Impact

- Spec: `openai-api-accounts`.
- Code: `app/modules/model_sources/forwarding.py`, `app/modules/proxy/api.py`, `app/modules/openai_api/images.py`.
