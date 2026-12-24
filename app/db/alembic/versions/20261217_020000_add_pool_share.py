"""Optional API key pool share. Existing fixed limits keep NULL.

Fork: upstream's parent, ``20261214_010000_add_account_subscription_info``, does
not exist here. The revision keeps its published id and descends from the
context branch, as the fork's subscription merge does.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261217_020000_add_pool_share"
down_revision = "20261213_000000_merge_context_and_telemetry_heads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {col["name"]: col for col in sa.inspect(op.get_bind()).get_columns("api_key_limits")}
    if "pool_share" in columns:
        column = columns["pool_share"]
        if not isinstance(column["type"], sa.Text) or not column["nullable"] or column["default"] is not None:
            raise RuntimeError("Unexpected api_key_limits.pool_share schema")
        return
    op.add_column("api_key_limits", sa.Column("pool_share", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("api_key_limits", "pool_share")
