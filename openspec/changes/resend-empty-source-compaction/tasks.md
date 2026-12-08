## 1. Implementation

- [x] 1.1 Project source summarization turns into the checkpoint below the settlement.
- [x] 1.2 Record the relayed failure's code when a completed source answer is relayed as a failure.
- [x] 1.3 Distinguish empty summaries (`model_source_compaction_empty`) and resend them once on the streamed and compact-endpoint paths.

## 2. Validation

- [x] 2.1 Tests: empty then summary, empty twice, invalid summary without resend, compact endpoint resend, request-log rows per attempt.
- [x] 2.2 Ruff, format, ty, full backend suite and `openspec validate --strict`.

