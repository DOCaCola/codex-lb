"""Merge the Codex context/notes branch with the account subscription info head.

Fork: account subscription end dates use the fork's own columns, so
``20261214_010000_add_account_subscription_info`` does not exist here. The
revision keeps its published id and descends from the context branch alone, so
later upstream revisions attach to it unchanged.
"""

revision = "20261218_000000_merge_context_and_subscription_heads"
down_revision = "20261213_000000_merge_context_and_telemetry_heads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
