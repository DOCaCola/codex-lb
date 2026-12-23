"""Join upstream account usage limits and bundle index with the fork's prediction settings."""

revision = "20261224_010000_merge_usage_limit_and_prediction_heads"
down_revision = (
    "20261224_000000_model_prediction_modes",
    "20261220_000000_merge_usage_limits_and_main_heads",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
