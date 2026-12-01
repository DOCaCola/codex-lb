## ADDED Requirements

### Requirement: Ultrafast requests bill published Ultrafast rates

The service SHALL read Ultrafast input, cached-input, cache-write and output
rates, and their long-context counterparts, from LiteLLM `_ultrafast` fields
and models.dev `ultrafast` modes. A request billed at the Ultrafast tier SHALL
use those rates instead of Standard or Priority rates. When the model has no
complete Ultrafast rates for the request's context band, the request SHALL
remain unpriced rather than billed at another tier.

#### Scenario: Published Ultrafast rates
- **GIVEN** the catalog publishes GPT-6.2 Sol Ultrafast at 3x its Standard rates
- **WHEN** an Ultrafast GPT-6.2 Sol request completes
- **THEN** its cost uses the Ultrafast rates

#### Scenario: Long-context Ultrafast request
- **GIVEN** a model with Ultrafast and long-context Ultrafast rates
- **WHEN** an Ultrafast request exceeds the long-context threshold
- **THEN** its cost uses the long-context Ultrafast rates

#### Scenario: Unpublished Ultrafast rates
- **GIVEN** a model without Ultrafast rates for the request's context band
- **WHEN** an Ultrafast request completes
- **THEN** its cost stays unpriced until the missing-cost repair finds published rates
