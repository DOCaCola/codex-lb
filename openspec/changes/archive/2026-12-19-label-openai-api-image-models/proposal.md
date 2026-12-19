## Why

The image route completion log and the `codex_lb_image_requests_total` and
`codex_lb_image_request_duration_seconds` metrics label each request with its
effective model. The label check accepted only bare `gpt-image` model IDs.
An image request served by an OpenAI API account carries the model
`openai-apikey/<model>`, so every such request was labelled `invalid`,
including every request that a `gpt-image-2` redirect sent to an API account.
Production labelled all 31 image requests on 2026-12-18 as `model=invalid`,
29 of them successful.

## What Changes

- The model label accepts the `openai-apikey/` source prefix in front of the
  `gpt-image` model ID shape and keeps the prefix in the label.
- Any other value is still labelled `invalid`, so the label stays bounded.

## Capabilities

### Modified Capabilities

- `images-api-compat`: the model label of image route observability.

## Impact

Logs and metrics show which image model served a request and whether an
OpenAI API account served it. Requests that were counted under
`model="invalid"` move to their own label value. No setting and no schema
change.
