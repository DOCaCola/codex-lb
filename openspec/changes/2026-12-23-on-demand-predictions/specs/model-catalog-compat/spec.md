## ADDED Requirements

### Requirement: Operators set composer predictions per model

Composer prediction modes MUST be stored one row per slug in `model_prediction_modes`, only for models the operator
changed. The modes are `automatic`, `on_demand` and `off`. A model without a row MUST use its default: `automatic` for
native subscription models and `on_demand` for streaming Claude, OpenRouter and Antigravity chat models. Predictions do
not apply to image models, OpenAI API-key models and OpenAI-compatible sources. A redirected model MUST use the mode of
the model that serves it. A change MUST take effect on the next capability request on every replica.

#### Scenario: Model without a choice
- **WHEN** a Claude model is enabled and the operator set nothing for it
- **THEN** its mode is `on_demand`

#### Scenario: Native model redirected to Claude
- **GIVEN** a redirect `gpt-5.4 -> anthropic/claude-opus-5-5` and no stored modes
- **WHEN** a client requests the capability document
- **THEN** `gpt-5.4` is listed with the on-demand models

### Requirement: Operators manage prediction modes through the settings API

`GET /api/settings/model-context-window-overrides` MUST report `prediction_mode` (`null` without a choice) and
`default_prediction_mode` (`null` where predictions don't apply or the model is redirected) per catalogue model.
`PUT /api/settings/model-prediction-modes/{slug}` with `{"mode": "..."}` MUST create or replace the mode; `DELETE` MUST
return the model to its default. Writes MUST require dashboard write access and be audited as `settings_changed` naming
`model_prediction_modes`.

#### Scenario: Model outside the catalogue
- **WHEN** a mode is stored for a slug that is not in the catalogue
- **THEN** the response is 400 with code `model_not_in_catalogue` and no row is written

#### Scenario: Model without predictions
- **WHEN** a mode is stored for an image model
- **THEN** the response is 400 with code `model_has_no_predictions`

#### Scenario: Redirected model
- **WHEN** a mode is stored for a redirect source
- **THEN** the response is 400 with code `model_redirect_conflict`

#### Scenario: Deleting an absent mode
- **WHEN** `DELETE` is called for a slug without a stored mode
- **THEN** the response is 404 with code `model_prediction_mode_not_found`
