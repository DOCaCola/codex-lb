## ADDED Requirements

### Requirement: Request logs filter by request type

The request-log listing SHALL accept repeated `requestOperation` values and return only rows whose retained operation is one of them, combined with every other filter, with a matching total. Unknown values MUST be rejected. The options endpoint SHALL return the retained operations present in visible logs, narrowed by the other filters. The Logs page SHALL offer them as a localized multi-select filter that is kept in the URL and cleared by Reset.

#### Scenario: Show only predictions
- **WHEN** the Logs page filters by Prediction
- **THEN** only composer-prediction rows are listed and counted

#### Scenario: Rows without a retained operation
- **WHEN** any request type is selected
- **THEN** rows without a retained operation are not listed
