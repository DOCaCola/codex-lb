"""Join the upstream API key pool share with the fork's migration head."""

revision = "20261224_020000_merge_pool_share_and_fork_heads"
down_revision = (
    "20261224_010000_merge_usage_limit_and_prediction_heads",
    "20261221_000000_merge_pool_share_and_main_heads",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
