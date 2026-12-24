"""Create reconciliation runs and breaks.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BigIntId = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "reconciliation_runs",
        sa.Column("id", BigIntId, primary_key=True),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("matched", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("breaks_found", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("trial_balance_ngwee", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_table(
        "reconciliation_breaks",
        sa.Column("id", BigIntId, primary_key=True),
        sa.Column("run_id", BigIntId, sa.ForeignKey("reconciliation_runs.id"), nullable=False),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("provider_reference", sa.String(64), nullable=False),
        sa.Column("our_record", sa.String(40), nullable=True),
        sa.Column("our_status", sa.String(20), nullable=True),
        sa.Column("provider_status", sa.String(20), nullable=True),
        sa.Column("our_amount_ngwee", sa.BigInteger(), nullable=True),
        sa.Column("provider_amount_ngwee", sa.BigInteger(), nullable=True),
        sa.Column("resolved", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("resolution_note", sa.String(500), nullable=True),
    )
    op.create_index("ix_reconciliation_breaks_run_id", "reconciliation_breaks", ["run_id"])


def downgrade() -> None:
    op.drop_index("ix_reconciliation_breaks_run_id", table_name="reconciliation_breaks")
    op.drop_table("reconciliation_breaks")
    op.drop_table("reconciliation_runs")
