## 1. Implementation

- [x] 1.1 Add ``continuation_store`` with 24-hour retention and use it for native HTTP fallback and for model sources.
- [x] 1.2 Let ``remember`` name the response a turn continued from, and leave that record one hour to live before pruning.
- [x] 1.3 Pass the continued response from ``SourceContinuation`` and from the native HTTP fallback request state, for completed turns only.

## 2. Validation

- [x] 2.1 Unit tests: retention outlasts a pause of hours and ends after a day, a continued record keeps an hour, and the budgets evict a superseded record before an older live one.
- [x] 2.2 Integration tests: a model-source turn and a native HTTP fallback turn supersede the history they continued from.
- [x] 2.3 Ruff, format, type check, both test suites, strict OpenSpec validation.
