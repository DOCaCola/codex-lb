## ADDED Requirements

### Requirement: Claude reset window names are open-ended

Grant discovery and claim settlement SHALL accept any non-empty window name of
at most 64 characters in a grant's cleared windows and a claim's cleared
windows. An unknown name MUST NOT make grant data malformed or a claim outcome
unknown. Reconciliation SHALL apply only to the named windows, and the
dashboard SHALL show an unknown window by its name.

#### Scenario: Claim clears an unknown window
- **WHEN** a claim answers `reset` with cleared windows `five_hour` and a new window name
- **THEN** the operation settles as reset and only restrictions for those named windows are invalidated

#### Scenario: Grant clears an unknown window
- **WHEN** grant discovery returns a grant that clears a new window name
- **THEN** the grant stays readable, counts as banked and remains eligible for manual and automatic redemption

#### Scenario: Empty window name
- **WHEN** a claim answer names an empty window
- **THEN** the answer is malformed and the outcome stays unknown
