"""the operator's composer prediction mode per model

Revision ID: 20261224_000000_model_prediction_modes
Revises: 20261223_000000_index_request_operations
Create Date: 2026-12-24

Adds ``model_prediction_modes``: one row per model slug whose composer
predictions the operator set. Models without a row use their provider's default.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261224_000000_model_prediction_modes"
down_revision = "20261223_000000_index_request_operations"
branch_labels = None
depends_on = None

_TABLE = "model_prediction_modes"


def upgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table(_TABLE):
        return
    op.create_table(
        _TABLE,
        sa.Column("slug", sa.String(), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("slug"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table(_TABLE):
        op.drop_table(_TABLE)
