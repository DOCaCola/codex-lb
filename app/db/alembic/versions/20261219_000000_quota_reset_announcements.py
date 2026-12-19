"""Announced Codex quota resets and the resets observed for them.

Revision ID: 20261219_000000_quota_reset_announcements
Revises: 20261218_000000_add_account_upstream_websocket_message_limit
Create Date: 2026-12-19
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261219_000000_quota_reset_announcements"
down_revision = "20261218_000000_add_account_upstream_websocket_message_limit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("quota_reset_announcements"):
        op.create_table(
            "quota_reset_announcements",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("resets_at", sa.DateTime(), nullable=False),
            sa.Column("comment", sa.String()),
            sa.Column("url", sa.Text()),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("closed_at", sa.DateTime()),
        )
    if not inspector.has_table("quota_reset_announcement_observations"):
        op.create_table(
            "quota_reset_announcement_observations",
            sa.Column(
                "announcement_id",
                sa.String(),
                sa.ForeignKey("quota_reset_announcements.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("account_id", sa.String(), sa.ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("window", sa.String(), primary_key=True),
            sa.Column("window_minutes", sa.Integer()),
            sa.Column("observed_at", sa.DateTime(), nullable=False),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table in ("quota_reset_announcement_observations", "quota_reset_announcements"):
        if inspector.has_table(table):
            op.drop_table(table)
