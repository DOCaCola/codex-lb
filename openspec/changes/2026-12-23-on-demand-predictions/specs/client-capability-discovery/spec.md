## MODIFIED Requirements

### Requirement: codex-lb capability document
The proxy SHALL serve `GET /backend-api/codex/codex-lb/capabilities` and `GET /v1/codex-lb/capabilities`, so the document resolves relative to any Codex provider base URL that targets codex-lb. The response SHALL be a JSON object with `object` set to `codex_lb.capabilities`, `service` set to `codex-lb`, and `capabilities` listing the client features codex-lb serves, each as an object with an `id` and the `models` it applies to. The endpoint SHALL apply the same proxy API-key authentication as the Codex model catalog. `composer_predictions` and `composer_predictions_manual` SHALL always be listed, with the chat models the key may use whose prediction mode is automatic or on demand respectively. Clients may start predictions on their own only for the former, and MUST NOT predict for models in neither list. `usage` SHALL be listed with every model a quota pool of the usage snapshot serves to the requesting key, unless the operator hides upstream quota from API-key clients.

#### Scenario: Desktop integration probes a provider
- **WHEN** a client requests `<base_url>/codex-lb/capabilities` with valid proxy credentials
- **THEN** the response identifies codex-lb and lists `composer_predictions` with the native models available to that key

#### Scenario: Routed source model
- **WHEN** a Claude or OpenRouter model is enabled in the catalog and the operator set no prediction mode for it
- **THEN** it is absent from the `composer_predictions` models and listed among the `composer_predictions_manual` and the `usage` models

#### Scenario: Operator changes a model's predictions
- **WHEN** the operator sets a Claude model to automatic, one native model to on demand and another to off
- **THEN** the Claude model is listed in `composer_predictions`, the first native model only in `composer_predictions_manual` and the other in neither

#### Scenario: Key with a model allowlist
- **WHEN** the requesting key may only use some native models
- **THEN** `composer_predictions` lists only those models and `composer_predictions_manual` is empty

#### Scenario: Upstream quota hidden from API keys
- **WHEN** the operator hides upstream quota from API-key clients
- **THEN** the document omits the `usage` capability

#### Scenario: Missing credentials
- **WHEN** API-key authentication is enabled and the request carries no valid key
- **THEN** the proxy rejects it with `invalid_api_key`, like the model catalog
