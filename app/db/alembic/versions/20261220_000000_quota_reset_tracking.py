"""Reset history, announcements without a time and tracker reports.

Revision ID: 20261220_000000_quota_reset_tracking
Revises: 20261219_000000_quota_reset_announcements
Create Date: 2026-12-20

Every detected reset is now kept in the quota_reset_events table. It replaces the
observations table, which only held resets attributed to an announcement.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261220_000000_quota_reset_tracking"
down_revision = "20261219_000000_quota_reset_announcements"
branch_labels = None
depends_on = None

_ANNOUNCEMENTS = "quota_reset_announcements"
_OBSERVATIONS = "quota_reset_announcement_observations"
_POST_CONSTRAINT = "uq_quota_reset_announcements_post_id"
_ADDED_TIMES = ("announced_at", "confirmed_at", "expired_at", "operator_edited_at")


def _announcement_columns() -> set[str]:
    return {str(column["name"]) for column in sa.inspect(op.get_bind()).get_columns(_ANNOUNCEMENTS)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table(_OBSERVATIONS):
        op.drop_table(_OBSERVATIONS)
    if "announced_at" not in _announcement_columns():
        with op.batch_alter_table(_ANNOUNCEMENTS) as batch_op:
            batch_op.alter_column("resets_at", existing_type=sa.DateTime(), nullable=True)
            for column in _ADDED_TIMES:
                batch_op.add_column(sa.Column(column, sa.DateTime(), nullable=True))
            batch_op.add_column(sa.Column("post_id", sa.String(), nullable=True))
            batch_op.create_unique_constraint(_POST_CONSTRAINT, ["post_id"])
        # Existing entries were all entered by the operator.
        op.execute(sa.text(f"UPDATE {_ANNOUNCEMENTS} SET announced_at = created_at, operator_edited_at = created_at"))
        with op.batch_alter_table(_ANNOUNCEMENTS) as batch_op:
            batch_op.alter_column("announced_at", existing_type=sa.DateTime(), nullable=False)
    if not inspector.has_table("quota_reset_events"):
        op.create_table(
            "quota_reset_events",
            sa.Column("id", sa.String(), primary_key=True),
            sa.Column("account_id", sa.String(), sa.ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False),
            sa.Column("window", sa.String(), nullable=False),
            sa.Column("window_minutes", sa.Integer()),
            sa.Column("kind", sa.String(), nullable=False),
            sa.Column("announcement_id", sa.String(), sa.ForeignKey(f"{_ANNOUNCEMENTS}.id", ondelete="SET NULL")),
            sa.Column("used_percent_before", sa.Float(), nullable=False),
            sa.Column("used_percent_after", sa.Float(), nullable=False),
            sa.Column("observed_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "announcement_id", "account_id", "window", name="uq_quota_reset_events_announcement_window"
            ),
        )
        op.create_index("ix_quota_reset_events_account_observed", "quota_reset_events", ["account_id", "observed_at"])
    if not inspector.has_table("quota_reset_announcement_sources"):
        op.create_table(
            "quota_reset_announcement_sources",
            sa.Column("provider", sa.String(), primary_key=True),
            sa.Column("post_id", sa.String(), primary_key=True),
            sa.Column("role", sa.String(), primary_key=True),
            sa.Column(
                "announcement_id",
                sa.String(),
                sa.ForeignKey(f"{_ANNOUNCEMENTS}.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("post_url", sa.Text(), nullable=False),
            sa.Column("posted_at", sa.DateTime(), nullable=False),
            sa.Column("first_seen_at", sa.DateTime(), nullable=False),
            sa.Column("expected_at", sa.DateTime()),
            sa.Column("post_text", sa.Text()),
            sa.Column("expired", sa.Boolean(), nullable=False),
        )
        op.create_index(
            "ix_quota_reset_announcement_sources_announcement_id",
            "quota_reset_announcement_sources",
            ["announcement_id"],
        )
    if not inspector.has_table("quota_reset_feeds"):
        op.create_table(
            "quota_reset_feeds",
            sa.Column("provider", sa.String(), primary_key=True),
            sa.Column("enabled", sa.Boolean(), nullable=False),
            sa.Column("checked_at", sa.DateTime()),
            sa.Column("succeeded_at", sa.DateTime()),
            sa.Column("data_at", sa.DateTime()),
            sa.Column("error", sa.String()),
            sa.Column("etag", sa.String()),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table in ("quota_reset_feeds", "quota_reset_announcement_sources", "quota_reset_events"):
        if inspector.has_table(table):
            op.drop_table(table)
    if "announced_at" in _announcement_columns():
        # The earlier schema requires a time for every entry.
        op.execute(sa.text(f"DELETE FROM {_ANNOUNCEMENTS} WHERE resets_at IS NULL"))
        with op.batch_alter_table(_ANNOUNCEMENTS) as batch_op:
            batch_op.drop_constraint(_POST_CONSTRAINT, type_="unique")
            batch_op.drop_column("post_id")
            for column in _ADDED_TIMES:
                batch_op.drop_column(column)
            batch_op.alter_column("resets_at", existing_type=sa.DateTime(), nullable=False)
    if not inspector.has_table(_OBSERVATIONS):
        op.create_table(
            _OBSERVATIONS,
            sa.Column(
                "announcement_id",
                sa.String(),
                sa.ForeignKey(f"{_ANNOUNCEMENTS}.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("account_id", sa.String(), sa.ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("window", sa.String(), primary_key=True),
            sa.Column("window_minutes", sa.Integer()),
            sa.Column("observed_at", sa.DateTime(), nullable=False),
        )
