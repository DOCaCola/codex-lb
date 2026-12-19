"""Converge the published upstream Codex context/notes history with the fork quota-reset history.

The upstream branch adds the Codex context ownership tables and the per-key
Astra notes opt-in. Neither overlaps a fork table or column, so the two
histories join without a schema change.
"""

from __future__ import annotations

revision = "20261220_010000_merge_upstream_codex_context_heads"
down_revision = (
    "20261220_000000_quota_reset_tracking",
    "20261218_000000_merge_context_and_subscription_heads",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
