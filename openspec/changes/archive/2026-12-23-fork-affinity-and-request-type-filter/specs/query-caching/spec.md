## ADDED Requirements

### Requirement: Request-type listing totals use the raw count

Demand rollups do not retain the request operation, so a listing total filtered by request type MUST use the exact raw count, and the selected types MUST be part of the total's cache identity. The filtered listing and the unfiltered request-type facet SHALL be served by `idx_logs_request_operation_time`, which covers only live rows on PostgreSQL.

#### Scenario: Filtered total follows an unfiltered one
- **GIVEN** the unfiltered listing total is cached
- **WHEN** the listing is filtered by a request type
- **THEN** the total equals the number of matching rows
