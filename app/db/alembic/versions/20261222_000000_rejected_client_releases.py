"""Remember client releases whose package could not be verified, so they are not downloaded again."""

import sqlalchemy as sa
from alembic import op

revision = "20261222_000000_rejected_client_releases"
down_revision = "20261220_020000_merge_credit_and_quota_heads"
branch_labels = None
depends_on = None

_COLUMNS = (("claude_version_state", "rejected_version"), ("antigravity_version_state", "rejected_sha512"))


def _has_column(table: str, column: str) -> bool:
    return any(existing["name"] == column for existing in sa.inspect(op.get_bind()).get_columns(table))


def upgrade() -> None:
    for table, column in _COLUMNS:
        if not _has_column(table, column):
            op.add_column(table, sa.Column(column, sa.String(), nullable=True))


def downgrade() -> None:
    for table, column in _COLUMNS:
        if _has_column(table, column):
            with op.batch_alter_table(table) as batch:
                batch.drop_column(column)
