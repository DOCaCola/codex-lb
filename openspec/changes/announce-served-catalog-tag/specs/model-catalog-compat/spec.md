## ADDED Requirements

### Requirement: The Codex catalog carries a content tag

The Codex catalog response SHALL carry a weak `ETag` derived only from the response content, so restarts and replicas serving the same catalog send the same tag.

#### Scenario: Same catalog twice

- **WHEN** a client downloads an unchanged catalog twice
- **THEN** both responses carry the same `ETag`

### Requirement: WebSocket turns announce the tag of the served Codex catalog

When upstream announces `x-models-etag` in a `codex.response.metadata` event, the proxy MUST replace it with the tag of the catalog it serves that client's API key and Codex version, no more than 60 seconds out of date. When that tag cannot be determined, the proxy MUST remove upstream's tag and MUST NOT fail the turn. Other events and headers MUST stay unchanged.

#### Scenario: Unchanged catalog

- **GIVEN** a Codex client downloaded the catalog
- **WHEN** it sends turns and the catalog does not change
- **THEN** each announced tag equals the `ETag` of its download

#### Scenario: API key policy changes during a connection

- **GIVEN** a client with an open WebSocket connection
- **WHEN** the models its API key allows change
- **THEN** within 60 seconds its turns announce the tag of the changed catalog

#### Scenario: Tag unavailable

- **WHEN** the catalog cannot be built or the client's Codex version is unknown
- **THEN** the turn completes and announces no catalog tag
