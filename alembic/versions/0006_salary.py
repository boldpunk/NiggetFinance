"""Оклад сотрудника для зарплатной ведомости

Revision ID: 0006
Revises: 0005
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("employees", sa.Column("salary_usd", sa.Numeric(18, 2), nullable=True))
    op.add_column("employees", sa.Column("salary_uzs", sa.Numeric(18, 2), nullable=True))


def downgrade() -> None:
    op.drop_column("employees", "salary_uzs")
    op.drop_column("employees", "salary_usd")
