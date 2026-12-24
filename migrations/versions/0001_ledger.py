"""Create the double-entry ledger tables.

Revision ID: 0001
Revises:
Create Date: 2026-11-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BigIntId = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "ledger_accounts",
        sa.Column("id", BigIntId, primary_key=True),
        sa.Column("code", sa.String(100), nullable=False, unique=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("type", sa.String(20), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False, server_default="ZMW"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_table(
        "journal_entries",
        sa.Column("id", BigIntId, primary_key=True),
        sa.Column("kind", sa.String(50), nullable=False),
        sa.Column("reference", sa.String(100), nullable=False),
        sa.Column("description", sa.String(500), nullable=False, server_default=""),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("kind", "reference", name="uq_journal_kind_reference"),
    )
    op.create_table(
        "postings",
        sa.Column("id", BigIntId, primary_key=True),
        sa.Column("entry_id", BigIntId, sa.ForeignKey("journal_entries.id"), nullable=False),
        sa.Column("account_id", BigIntId, sa.ForeignKey("ledger_accounts.id"), nullable=False),
        sa.Column("amount_ngwee", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_postings_entry_id", "postings", ["entry_id"])
    op.create_index("ix_postings_account_id", "postings", ["account_id"])


def downgrade() -> None:
    op.drop_index("ix_postings_account_id", table_name="postings")
    op.drop_index("ix_postings_entry_id", table_name="postings")
    op.drop_table("postings")
    op.drop_table("journal_entries")
    op.drop_table("ledger_accounts")
