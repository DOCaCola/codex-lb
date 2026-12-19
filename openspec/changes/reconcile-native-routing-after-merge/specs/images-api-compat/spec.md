# images-api-compat delta

## ADDED Requirements

### Requirement: Native image requests retain admission and error evidence

Native image dispatch SHALL acquire account stream capacity until completion or cancellation. Only upstream diagnostic IDs of 1 to 256 visible ASCII characters may be relayed. A failed body read before downstream commitment MUST retain upstream error status, validated diagnostic ID and valid Retry-After. A broken success body MUST produce 502. Ambiguous POSTs MUST NOT be replayed.

#### Scenario: Upstream closes during a rate limit error
- **WHEN** the provider truncates a 429 after sending diagnostic headers
- **THEN** the client receives 429 with safe diagnostic headers and resources are released exactly once
