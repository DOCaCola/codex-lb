"""Add the upstream WebSocket message limit each account last announced.

Revision ID: 20261218_000000_add_account_upstream_websocket_message_limit
Revises: 20261215_000000_merge_upstream_model_source_heads
Create Date: 2026-12-18

NULL means no limit is known, which keeps the default create budget for the
account until its next handshake announces one.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261218_000000_add_account_upstream_websocket_message_limit"
down_revision = "20261215_000000_merge_upstream_model_source_heads"
branch_labels = None
depends_on = None

_TABLE = "accounts"
_COLUMN = "upstream_websocket_max_message_bytes"


def _has_column() -> bool:
    return _COLUMN in {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    if not _has_column():
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.Integer(), nullable=True))


def downgrade() -> None:
    if _has_column():
        op.drop_column(_TABLE, _COLUMN)
