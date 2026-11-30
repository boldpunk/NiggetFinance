"""transactions.source_line: несколько операций из одного многострочного сообщения

Revision ID: 0002
Revises: 0001
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("transactions", sa.Column("source_line", sa.Integer(), server_default="0", nullable=False))
    op.drop_constraint("ux_transactions_source_message", "transactions", type_="unique")
    op.create_unique_constraint("ux_transactions_source_message", "transactions",
                                ["source_chat_id", "source_message_id", "source_line"])


def downgrade() -> None:
    op.drop_constraint("ux_transactions_source_message", "transactions", type_="unique")
    op.create_unique_constraint("ux_transactions_source_message", "transactions", ["source_chat_id", "source_message_id"])
    op.drop_column("transactions", "source_line")
