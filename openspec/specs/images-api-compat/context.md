# Images API compatibility context

## Purpose and scope

codex-lb exposes OpenAI-compatible `/v1/images/*` endpoints and Codex-native
routes below `/backend-api/codex/images/*`. Native routes forward Codex JSON
to the ChatGPT image endpoints with scoped account selection and API-key
policy. Public `/v1/images/*` remains a Responses tool adapter, including
multipart edit and streaming translation support.

Codex client setup is part of this compatibility boundary. A working server
route is insufficient when a custom-provider gateway hides the image tool
before it makes an HTTP request.

## Model discovery and direct API example

`GET /v1/models` and `GET /backend-api/codex/models` expose catalog models;
they do not enumerate every model accepted by the Images compatibility
adapter. An absent `gpt-image-2` entry therefore does not, by itself, mean
that image generation is unavailable. The public Images model defaults to
`gpt-image-2`; the internal Responses host model is selected separately.

For a deployment exposing the Images routes, this direct request generates
one image and saves the JSON response (including `data[0].b64_json`):

```bash
curl --fail-with-body http://127.0.0.1:2455/v1/images/generations \
  -H "Authorization: Bearer ${CODEX_LB_API_KEY}" \
  -H 'Content-Type: application/json' \
  -d '{"model":"gpt-image-2","prompt":"A blue ceramic mug on a wooden table","n":1,"size":"1024x1024","quality":"medium"}' \
  -o image-response.json
```

Use a key issued by your deployment when API-key authentication is enabled;
omit the Authorization header when authentication is disabled. Successful
requests consume upstream quota. A catalog entry is not proof of account
entitlement, and a key's model allowlist still applies to Images requests.

When diagnosing failures, distinguish an unavailable route in an older
deployment from authentication/model-policy errors and upstream host or account
errors. If the direct API works but Codex does not expose `$imagegen`, check
the provider eligibility and session initialization notes below instead of
adding a catalog model or hardcoding the internal host.

## Codex provider eligibility

Codex has two distinct provider-authentication paths that can make built-in
image generation eligible:

1. A provider with `requires_openai_auth = true` and current authentication
   backed by Codex. This is the path used by the standard codex-lb examples in
   the README; it does not require an actor-authorization header.
2. A provider that deliberately skips OpenAI login with
   `requires_openai_auth = false` and supplies a non-empty
   `x-openai-actor-authorization` entry in `http_headers`.

For the second path, a minimal provider fragment is:

```toml
base_url = "http://127.0.0.1:2455/backend-api/codex"
wire_api = "responses"
requires_openai_auth = false
http_headers = { "x-openai-actor-authorization" = "codex-lb" }
```

The static `codex-lb` value is a non-secret client capability marker. It does
not authenticate requests to codex-lb. A deployment that requires codex-lb API
key authentication must still configure `env_key = "CODEX_LB_API_KEY"` and
provide that credential independently.

## Verified upstream behavior

This contract was checked against `openai/codex` commit
[`0d1733b5e9ea027a0ff9d75cc3e11103f045f1ce`](https://github.com/openai/codex/commit/0d1733b5e9ea027a0ff9d75cc3e11103f045f1ce)
(2026-07-10):

- Codex recognizes the actor-authorized path only when
  `requires_openai_auth` is false and `http_headers` contains a
  case-insensitive, non-empty `x-openai-actor-authorization` entry
  ([source](https://github.com/openai/codex/blob/0d1733b5e9ea027a0ff9d75cc3e11103f045f1ce/codex-rs/model-provider-info/src/lib.rs#L400-L408)).
- Image-tool planning accepts either that actor-authorized path or
  `requires_openai_auth = true` with current Codex-backend authentication. It
  also checks provider image-generation capability and model image input
  modality before exposing the tool
  ([source](https://github.com/openai/codex/blob/0d1733b5e9ea027a0ff9d75cc3e11103f045f1ce/codex-rs/core/src/tools/spec_plan.rs#L372-L399)).
- The standalone image extension applies the corresponding provider eligibility
  checks before registering its tool
  ([source](https://github.com/openai/codex/blob/0d1733b5e9ea027a0ff9d75cc3e11103f045f1ce/codex-rs/ext/image-generation/src/extension.rs#L36-L45)).
- The published Codex configuration schema supports provider `http_headers` as
  a string-to-string map in `config.toml`
  ([configuration reference](https://developers.openai.com/codex/config-reference/)).

These conditions are alternatives. Adding the actor marker to a provider that
keeps `requires_openai_auth = true` does not activate the actor-authorized path.

## Constraints and security boundary

- The marker MUST NOT be described as authentication accepted by codex-lb.
- The marker does not replace `Authorization: Bearer ...` when API-key auth is
  enabled.
- The header value must be non-empty. No secret storage or rotation mechanism is
  appropriate for the static `codex-lb` value.
- The provider `base_url` remains the Codex base, not `/v1`, because the built-in
  image client joins `images/generations` and `images/edits` directly onto it.

## Failure modes and operations

- A `requires_openai_auth = false` provider without the marker does not satisfy
  the actor-authorized eligibility path.
- Provider capability state is initialized for a thread. Start a new Codex
  session after changing provider eligibility settings.
- A missing or invalid codex-lb API key still produces the normal proxy
  authentication error even when the actor marker is present.
- Route-level validation and upstream errors remain governed by the normative
  requirements in [spec.md](./spec.md).

## Example user flow

1. Choose the Codex-backed authentication path documented in the README, or
   configure both `requires_openai_auth = false` and the actor marker.
2. Preserve `env_key = "CODEX_LB_API_KEY"` when the deployment requires it.
3. Start a new CLI or IDE session and invoke `$imagegen`.
4. When the remaining model and feature gates allow the tool, Codex posts to
   `/backend-api/codex/images/generations` or
   `/backend-api/codex/images/edits`; codex-lb forwards it to the corresponding
   native ChatGPT image endpoint.

## Native transport fidelity

Codex commit `c4017a87aacc7558002b7cb510025e967c1d765e` uses the active
provider's URL and authentication for standalone image requests. With ChatGPT
authentication the upstream base is `https://chatgpt.com/backend-api/codex`;
no platform API-key exchange is involved. Native forwarding preserves image
metadata, generation IDs, request IDs and upstream errors rather than translating
them through a Luna Responses tool call. This works independently of whether
the conversation itself uses a LiteLLM/OpenAI-compatible model source.

Native image operations are non-idempotent. The proxy does not retry after
dispatch and does not follow redirects; the Codex client may still retry 5xx
according to its own policy. Reference URLs are forwarded, never fetched
locally. Responses are bounded to 100 MiB, and prompts/image bytes are omitted
from payload traces. Unknown usage releases the token reservation rather than
inventing charges. A native failure does not trigger a paid-API fallback.

Verification uses mocked upstreams and loopback HTTP servers; it does not
establish image entitlement or service availability for a particular real
account. No live generation or production deployment was performed.

## Native image accounting

Native image accounting uses one request-owned usage snapshot for both API-key
settlement and request-log persistence, including cached input counts. Request
logs therefore expose the existing API-equivalent price estimate whenever
upstream supplies usage, even if the caller has no quota reservation. For
example, 3 input tokens (2 cached) and 7 output tokens use the existing
gpt-image-2 rates to estimate $0.000219. This is not a subscription charge.
Missing or malformed usage remains unknown; explicit zero usage remains zero.
Historical requests whose usage was not persisted cannot be backfilled from
their model name and duration alone. No pricing-rate changes accompany this fix.

## Internal host compatibility

Default account probes prefer `gpt-5.6-luna`, then `gpt-5.5`, using registry
plan visibility and suppression; public Images requests are forwarded natively
and need no host model. With neither candidate available, probes default to
Luna. For example, a stale catalog still advertising both now
selects Luna rather than the withdrawn host reported in #2134. Visibility does
not establish account entitlement. Existing errors are preserved; no host retry
is performed. Public image models and explicit account-probe models are unchanged.
