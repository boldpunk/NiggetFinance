"""Справочник клиентов

Revision ID: 0005
Revises: 0004
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "clients",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("phone", sa.String(50), nullable=False, server_default=""),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("author_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ux_clients_name", "clients", [sa.literal_column("lower(name)")], unique=True)
    op.add_column("objects", sa.Column("client_id", sa.Integer(), sa.ForeignKey("clients.id"), nullable=True))
    op.create_index("ix_objects_client_id", "objects", ["client_id"])
    # клиенты из уже заполненных объектов (одно имя без учёта регистра — один клиент)
    op.execute("""
        insert into clients (name, phone)
        select distinct on (lower(btrim(client_name))) btrim(client_name), coalesce(client_phone, '')
        from objects where btrim(coalesce(client_name, '')) <> ''
        order by lower(btrim(client_name)), (client_phone = '') , id
    """)
    op.execute("""
        update objects o set client_id = c.id from clients c
        where btrim(coalesce(o.client_name, '')) <> '' and lower(btrim(o.client_name)) = lower(c.name)
    """)


def downgrade() -> None:
    op.drop_index("ix_objects_client_id", "objects")
    op.drop_column("objects", "client_id")
    op.drop_index("ux_clients_name", "clients")
    op.drop_table("clients")
