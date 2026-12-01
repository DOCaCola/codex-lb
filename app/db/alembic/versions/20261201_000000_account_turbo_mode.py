"""account turbo mode

Revision ID: 20261201_000000_account_turbo_mode
Revises: 20261127_000000_model_display_names
Create Date: 2026-12-01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261201_000000_account_turbo_mode"
down_revision = "20261127_000000_model_display_names"
branch_labels = None
depends_on = None


def _columns() -> list[sa.Column]:
    return [
        sa.Column("turbo_enabled_at", sa.DateTime(), nullable=True),
        sa.Column("turbo_ultrafast", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("turbo_auto_off", sa.Boolean(), server_default=sa.true(), nullable=False),
    ]


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("accounts"):
        return
    existing = {column["name"] for column in inspector.get_columns("accounts")}
    for column in _columns():
        if column.name not in existing:
            op.add_column("accounts", column)


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("accounts"):
        return
    existing = {column["name"] for column in inspector.get_columns("accounts")}
    for column in reversed(_columns()):
        if column.name in existing:
            op.drop_column("accounts", column.name)
