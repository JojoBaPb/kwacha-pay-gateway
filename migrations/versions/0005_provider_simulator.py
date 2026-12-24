"""Create the provider simulator's own table.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BigIntId = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "sim_transactions",
        sa.Column("id", BigIntId, primary_key=True),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("reference_id", sa.String(64), nullable=False, unique=True),
        sa.Column("external_id", sa.String(64), nullable=False),
        sa.Column("msisdn", sa.String(12), nullable=False),
        sa.Column("amount_ngwee", sa.BigInteger(), nullable=False),
        sa.Column("scenario", sa.String(30), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(64), nullable=True),
        sa.Column("financial_transaction_id", sa.String(64), nullable=True),
        sa.Column("callback_url", sa.String(500), nullable=True),
        sa.Column("callbacks_to_send", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decide_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_sim_transactions_decide_at", "sim_transactions", ["decide_at"])


def downgrade() -> None:
    op.drop_index("ix_sim_transactions_decide_at", table_name="sim_transactions")
    op.drop_table("sim_transactions")
