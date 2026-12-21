## Decisions

Keep client-supplied previous response handling separate from proxy-injected anchors. Only trim proven echoes on the owning connection. Retain the original materialized history for retries. Clear signatures together with anchors on reconnect.

Use published Codex text credit rates independently of USD pricing. Time-limited multipliers use the original request time. Preserve unknown USD costs and cache-write data. Refuse unpriced requests only where a credit rule requires pricing. Add a no-op Alembic join after both existing heads.

## Verification

Test the bridge, WebSocket, cache invalidation, usage, credit migration and rollback under isolated databases. No live provider traffic.
