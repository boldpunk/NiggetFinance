"""Объекты и долги клиентов, подотчёт, фото чеков, регулярные платежи

Revision ID: 0004
Revises: 0003
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "objects",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(300), nullable=False),
        sa.Column("client_name", sa.String(200), nullable=False, server_default=""),
        sa.Column("client_phone", sa.String(50), nullable=False, server_default=""),
        sa.Column("contract_usd", sa.Numeric(18, 2), nullable=True),
        sa.Column("contract_uzs", sa.Numeric(18, 2), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("author_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("status in ('active','closed')", name="ck_objects_status"),
    )
    op.create_index("ux_objects_name", "objects", [sa.literal_column("lower(name)")], unique=True)
    op.add_column("transactions", sa.Column("object_id", sa.Integer(), sa.ForeignKey("objects.id"), nullable=True))
    op.create_index("ix_transactions_object_id", "transactions", ["object_id"])
    # объекты из уже записанных операций
    op.execute("""
        insert into objects (name)
        select distinct on (lower(btrim(object))) btrim(object) from transactions
        where btrim(coalesce(object, '')) <> '' order by lower(btrim(object)), id
    """)
    op.execute("""
        update transactions t set object_id = o.id from objects o
        where btrim(coalesce(t.object, '')) <> '' and lower(btrim(t.object)) = lower(o.name)
    """)

    op.add_column("accounts", sa.Column("holder_kind", sa.String(20), nullable=True))
    op.add_column("accounts", sa.Column("holder_id", sa.Integer(), nullable=True))
    op.drop_constraint("ck_accounts_kind", "accounts", type_="check")
    op.create_check_constraint("ck_accounts_kind", "accounts", "kind in ('cash','card','bank','other','advance')")

    op.create_table(
        "transaction_files",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("transaction_id", sa.Integer(), sa.ForeignKey("transactions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("file_id", sa.String(300), nullable=False),
        sa.Column("file_unique_id", sa.String(100), nullable=False, server_default=""),
        sa.Column("kind", sa.String(20), nullable=False, server_default="photo"),
        sa.Column("author_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_transaction_files_transaction_id", "transaction_files", ["transaction_id"])

    op.create_table(
        "recurring_payments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("template", sa.Text(), nullable=False),
        sa.Column("day_of_month", sa.Integer(), nullable=True),
        sa.Column("weekday", sa.Integer(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_fired_on", sa.Date(), nullable=True),
        sa.Column("author_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("(day_of_month is null) <> (weekday is null)", name="ck_recurring_schedule"),
        sa.CheckConstraint("day_of_month is null or day_of_month between 1 and 31", name="ck_recurring_day"),
        sa.CheckConstraint("weekday is null or weekday between 0 and 6", name="ck_recurring_weekday"),
    )


def downgrade() -> None:
    op.drop_table("recurring_payments")
    op.drop_index("ix_transaction_files_transaction_id", "transaction_files")
    op.drop_table("transaction_files")
    op.drop_constraint("ck_accounts_kind", "accounts", type_="check")
    op.create_check_constraint("ck_accounts_kind", "accounts", "kind in ('cash','card','bank','other')")
    op.drop_column("accounts", "holder_id")
    op.drop_column("accounts", "holder_kind")
    op.drop_index("ix_transactions_object_id", "transactions")
    op.drop_column("transactions", "object_id")
    op.drop_index("ux_objects_name", "objects")
    op.drop_table("objects")
