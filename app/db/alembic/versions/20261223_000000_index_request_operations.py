"""Index the request-type filter and facet of the request logs.

Revision ID: 20261223_000000_index_request_operations
Revises: 20261222_000000_rejected_client_releases
"""

import sqlalchemy as sa
from alembic import op

revision = "20261223_000000_index_request_operations"
down_revision = "20261222_000000_rejected_client_releases"
branch_labels = None
depends_on = None

_INDEX = "idx_logs_request_operation_time"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        with op.get_context().autocommit_block():
            invalid = bind.execute(
                sa.text(
                    "SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                    "WHERE c.relname = :name AND NOT i.indisvalid"
                ),
                {"name": _INDEX},
            ).scalar()
            if invalid:
                op.execute(sa.text(f"DROP INDEX CONCURRENTLY {_INDEX}"))
            op.execute(
                sa.text(
                    f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {_INDEX} "
                    "ON request_logs (request_operation, requested_at DESC, id DESC) "
                    "WHERE deleted_at IS NULL"
                )
            )
        return
    # SQLite skip-scans facets before it checks visibility, so its index covers every row.
    op.create_index(
        _INDEX,
        "request_logs",
        ["request_operation", sa.text("requested_at DESC"), sa.text("id DESC")],
        if_not_exists=True,
    )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        with op.get_context().autocommit_block():
            op.execute(sa.text(f"DROP INDEX CONCURRENTLY IF EXISTS {_INDEX}"))
        return
    op.drop_index(_INDEX, table_name="request_logs", if_exists=True)
