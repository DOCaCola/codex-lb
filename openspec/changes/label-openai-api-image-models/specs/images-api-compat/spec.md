## MODIFIED Requirements

### Requirement: Image routes expose bounded operational observability

The system SHALL emit structured route-completion logs and Prometheus metrics for `/v1/images/generations` and `/v1/images/edits`. Observability labels MUST be bounded to route, model, stream flag, HTTP status, and outcome, and MUST NOT include prompts, image bytes, file names, access tokens, or raw upstream payloads. The model label MUST be the effective model when it matches the `gpt-image` model ID shape (family, optional variant, optional dated snapshot), optionally preceded by the `openai-apikey/` source prefix of a model served by an OpenAI API account, `unknown` when absent and `invalid` otherwise. The duration start time MUST be captured at HTTP ingress, before authentication, body admission, or handler execution, by a pure ASGI middleware that stores it in the request scope state; pre-handler rejections MUST measure duration from that ingress start time. A streamed response MUST record its observation once, when the stream ends, with the stream outcome.

#### Scenario: Successful image request records completion telemetry

- **WHEN** an `/v1/images/generations` or `/v1/images/edits` request completes successfully
- **THEN** the service emits an `images_route_complete` log line with the public image route, public model, stream flag, status, outcome, and duration
- **AND** increments `codex_lb_image_requests_total` and observes `codex_lb_image_request_duration_seconds` with the same bounded labels

#### Scenario: New image model releases keep their label

- **WHEN** a request uses a model such as `gpt-image-2.6-flare`
- **THEN** the model label is that model ID

#### Scenario: OpenAI API account image models keep their label

- **WHEN** an image request is served by an OpenAI API account as `openai-apikey/gpt-image-2.6-sunburst`, either requested directly or reached through a model redirect
- **THEN** the model label is `openai-apikey/gpt-image-2.6-sunburst`

#### Scenario: Other model values share one label

- **WHEN** the effective model is not a `gpt-image` model ID, or carries any other prefix
- **THEN** the model label is `invalid`

#### Scenario: Failed image request records completion telemetry

- **WHEN** an image request is rejected by validation or fails upstream
- **THEN** the service emits the same bounded `images_route_complete` fields with a non-success outcome
- **AND** increments the image request counter and duration histogram without logging prompt or binary image content

#### Scenario: Pre-handler rejection measures duration from ingress

- **WHEN** an image route request is rejected before its handler runs (for example an oversized multipart upload or a missing API key)
- **THEN** the recorded duration uses the start time stamped into the request scope state at HTTP ingress
- **AND** non-image HTTP paths and WebSocket scopes receive no such stamp
