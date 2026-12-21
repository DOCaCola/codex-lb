"""Join upstream key credit counters with the fork's Codex quota and context history."""

revision = "20261220_020000_merge_credit_and_quota_heads"
down_revision = (
    "20261220_010000_merge_upstream_codex_context_heads",
    "20261219_000000_scale_api_key_credit_counters",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
