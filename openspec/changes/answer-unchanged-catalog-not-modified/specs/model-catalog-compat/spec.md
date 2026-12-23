## ADDED Requirements

### Requirement: An unchanged Codex catalog is not sent again

When a Codex catalog request carries `If-None-Match` and it matches the current catalog's `ETag` by weak comparison, the proxy MUST answer `304 Not Modified` without a body and with the same `ETag`, `Cache-Control` and `Vary` headers. Otherwise it MUST send the full catalog. API key authentication and limits MUST apply to both answers.

#### Scenario: Client holds the current catalog

- **WHEN** a client requests the catalog with the `ETag` of its last download and the catalog has not changed
- **THEN** the proxy answers `304` without a body

#### Scenario: Client holds an older catalog

- **WHEN** a client requests the catalog with the `ETag` of an older catalog
- **THEN** the proxy sends the full current catalog with its `ETag`
