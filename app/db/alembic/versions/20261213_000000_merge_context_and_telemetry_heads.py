"""Merge the Codex context/notes history with telemetry v2 head.

Fork: telemetry is removed, so ``20260909_070000_expand_telemetry_v2`` does not
exist here. The revision keeps its published id and descends from the context
branch alone, so later upstream revisions attach to it unchanged.
"""

revision = "20261213_000000_merge_context_and_telemetry_heads"
down_revision = "20260924_000000_merge_astra_notes_and_scim_overflow_heads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
