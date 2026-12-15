"""Converge published upstream model-source and fork turbo-mode migration histories.

Upstream records cache-write usage of request logs in
``request_logs.cache_write_input_tokens``; the fork records it in
``request_logs.cache_creation_tokens``. Values written by upstream are folded
into the fork column before the duplicate column is dropped.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261215_000000_merge_upstream_model_source_heads"
down_revision = (
    "20261201_000000_account_turbo_mode",
    "20261212_050000_usage_response_time",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE request_logs SET cache_creation_tokens = cache_write_input_tokens "
        "WHERE cache_creation_tokens IS NULL AND cache_write_input_tokens IS NOT NULL"
    )
    with op.batch_alter_table("request_logs") as batch_op:
        batch_op.drop_column("cache_write_input_tokens")


def downgrade() -> None:
    with op.batch_alter_table("request_logs") as batch_op:
        batch_op.add_column(sa.Column("cache_write_input_tokens", sa.Integer(), nullable=True))
