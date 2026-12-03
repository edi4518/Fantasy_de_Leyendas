"""Migrate monetary columns (presupuesto, precio, precio_compra, costo_total) from Float to Numeric(10, 2).

Revision ID: 0002_monetary_numeric
Revises: 0001_initial_schema
Create Date: 2026-12-03
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0002_monetary_numeric"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.alter_column(
            "presupuesto",
            existing_type=sa.Float(),
            type_=sa.Numeric(precision=10, scale=2),
            existing_nullable=False,
            existing_server_default="150.00",
        )

    with op.batch_alter_table("players") as batch_op:
        batch_op.alter_column(
            "precio",
            existing_type=sa.Float(),
            type_=sa.Numeric(precision=10, scale=2),
            existing_nullable=False,
            existing_server_default="0.0",
        )

    with op.batch_alter_table("user_players") as batch_op:
        batch_op.alter_column(
            "precio_compra",
            existing_type=sa.Float(),
            type_=sa.Numeric(precision=10, scale=2),
            existing_nullable=False,
            existing_server_default="0.00",
        )

    with op.batch_alter_table("plantillas") as batch_op:
        batch_op.alter_column(
            "costo_total",
            existing_type=sa.Float(),
            type_=sa.Numeric(precision=10, scale=2),
            existing_nullable=False,
            existing_server_default="0.00",
        )


def downgrade() -> None:
    with op.batch_alter_table("plantillas") as batch_op:
        batch_op.alter_column(
            "costo_total",
            existing_type=sa.Numeric(precision=10, scale=2),
            type_=sa.Float(),
            existing_nullable=False,
            existing_server_default="0.00",
        )

    with op.batch_alter_table("user_players") as batch_op:
        batch_op.alter_column(
            "precio_compra",
            existing_type=sa.Numeric(precision=10, scale=2),
            type_=sa.Float(),
            existing_nullable=False,
            existing_server_default="0.00",
        )

    with op.batch_alter_table("players") as batch_op:
        batch_op.alter_column(
            "precio",
            existing_type=sa.Numeric(precision=10, scale=2),
            type_=sa.Float(),
            existing_nullable=False,
            existing_server_default="0.0",
        )

    with op.batch_alter_table("users") as batch_op:
        batch_op.alter_column(
            "presupuesto",
            existing_type=sa.Numeric(precision=10, scale=2),
            type_=sa.Float(),
            existing_nullable=False,
            existing_server_default="150.00",
        )
