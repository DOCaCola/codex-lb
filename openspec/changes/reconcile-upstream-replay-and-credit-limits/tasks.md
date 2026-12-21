## 1. Integrate and verify
- [x] 1.1 Resolve replay ownership and retain fork-specific retry and history handling.
- [x] 1.2 Reconcile key accounting, pricing and migration heads.
- [x] 1.3 Verify routing cleanup, credit accounting, migration and canonical specifications.

## Local verification

- Reviewed fork base `a48e19729` and upstream `bae385d6c..727d4f7a5`. Later upstream account bundles and documentation are outside this merge.
- Tested HTTP bridge and direct WebSocket replay, forced HTTP, retry cancellation, revoked credentials, Turbo, Persistent, cache writes and key budgets with local test doubles.
- SQLite and disposable PostgreSQL 17 both upgraded to a single head without schema drift. PostgreSQL also passed the eight PostgreSQL-only durability cases. The credit migration tests cover conversion, downgrade and replay.
- Lint passed. The four change specifications passed strict validation. Strict validation of the three canonical capabilities reports the same 231 warnings as the fork base. Type checking reports 1,045 diagnostics against 1,119 on the base, with no new diagnostics.
- No live provider calls, hosted checks, production migrations or deployment.
