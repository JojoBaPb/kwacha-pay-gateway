"""Create refunds, and let the simulator tell collections from refunds.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BigIntId = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "refunds",
        sa.Column("id", BigIntId, primary_key=True),
        sa.Column("public_id", sa.String(40), nullable=False, unique=True),
        sa.Column("payment_id", BigIntId, sa.ForeignKey("payments.id"), nullable=False),
        sa.Column("merchant_id", BigIntId, sa.ForeignKey("merchants.id"), nullable=False),
        sa.Column("amount_ngwee", sa.BigInteger(), nullable=False),
        sa.Column("reason", sa.String(200), nullable=False, server_default=""),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("failure_reason", sa.String(64), nullable=True),
        sa.Column("provider_reference", sa.String(64), nullable=False, unique=True),
        sa.Column("provider_receipt", sa.String(64), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_refunds_payment_id", "refunds", ["payment_id"])
    op.create_index("ix_refunds_merchant_id", "refunds", ["merchant_id"])
    op.create_index("ix_refunds_status", "refunds", ["status"])

    op.add_column(
        "sim_transactions",
        sa.Column("kind", sa.String(20), nullable=False, server_default="collection"),
    )
    op.add_column(
        "merchants",
        sa.Column("balance_version", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    with op.batch_alter_table("merchants") as batch:
        batch.drop_column("balance_version")
    with op.batch_alter_table("sim_transactions") as batch:
        batch.drop_column("kind")
    op.drop_index("ix_refunds_status", table_name="refunds")
    op.drop_index("ix_refunds_merchant_id", table_name="refunds")
    op.drop_index("ix_refunds_payment_id", table_name="refunds")
    op.drop_table("refunds")
