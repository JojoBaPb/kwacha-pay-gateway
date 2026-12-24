"""Compliance: KYC tiers, encrypted phone numbers, AML flags and the audit log.

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-13

Data migration: every existing phone number is encrypted and fingerprinted, then the
plain-text column is dropped. DATA_ENCRYPTION_KEYS and SECRET_PEPPER must be set
exactly as the running app will use them.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app import crypto

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BigIntId = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    # 1. Merchant KYC tier
    op.add_column(
        "merchants", sa.Column("kyc_tier", sa.String(20), nullable=False, server_default="basic")
    )

    # 2. Encrypt existing phone numbers, then drop the plain-text column
    op.add_column("payments", sa.Column("payer_msisdn_encrypted", sa.Text(), nullable=True))
    op.add_column("payments", sa.Column("payer_hash", sa.String(64), nullable=True))
    op.add_column(
        "payments", sa.Column("personal_data_erased_at", sa.DateTime(timezone=True), nullable=True)
    )
    conn = op.get_bind()
    for row in conn.execute(sa.text("SELECT id, payer_msisdn FROM payments")).all():
        conn.execute(
            sa.text(
                "UPDATE payments SET payer_msisdn_encrypted = :e, payer_hash = :h WHERE id = :id"
            ),
            {
                "e": crypto.encrypt(row.payer_msisdn),
                "h": crypto.fingerprint(row.payer_msisdn),
                "id": row.id,
            },
        )
    with op.batch_alter_table("payments") as batch:
        batch.drop_column("payer_msisdn")
    op.create_index("ix_payments_payer_hash", "payments", ["payer_hash"])

    # 3. AML flags and the audit log
    op.create_table(
        "compliance_flags",
        sa.Column("id", BigIntId, primary_key=True),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("payment_id", BigIntId, sa.ForeignKey("payments.id"), nullable=False),
        sa.Column("merchant_id", BigIntId, sa.ForeignKey("merchants.id"), nullable=False),
        sa.Column("payer_hash", sa.String(64), nullable=True),
        sa.Column("details", sa.String(500), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="open"),
        sa.Column("review_by", sa.Date(), nullable=False),
        sa.Column("review_note", sa.String(500), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    for column in ("payment_id", "merchant_id", "payer_hash", "status"):
        op.create_index(f"ix_compliance_flags_{column}", "compliance_flags", [column])

    op.create_table(
        "audit_log",
        sa.Column("id", BigIntId, primary_key=True),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("action", sa.String(100), nullable=False),
        sa.Column("target", sa.String(100), nullable=False),
        sa.Column("details", sa.Text(), nullable=False, server_default="{}"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )


def downgrade() -> None:
    op.drop_table("audit_log")
    for column in ("status", "payer_hash", "merchant_id", "payment_id"):
        op.drop_index(f"ix_compliance_flags_{column}", table_name="compliance_flags")
    op.drop_table("compliance_flags")

    # Decrypt back into a plain-text column (erased numbers become "erased")
    op.add_column("payments", sa.Column("payer_msisdn", sa.String(12), nullable=True))
    conn = op.get_bind()
    for row in conn.execute(sa.text("SELECT id, payer_msisdn_encrypted FROM payments")).all():
        plain = (
            crypto.decrypt(row.payer_msisdn_encrypted) if row.payer_msisdn_encrypted else "erased"
        )
        conn.execute(
            sa.text("UPDATE payments SET payer_msisdn = :p WHERE id = :id"),
            {"p": plain, "id": row.id},
        )
    op.drop_index("ix_payments_payer_hash", table_name="payments")
    with op.batch_alter_table("payments") as batch:
        batch.alter_column("payer_msisdn", existing_type=sa.String(12), nullable=False)
        batch.drop_column("personal_data_erased_at")
        batch.drop_column("payer_hash")
        batch.drop_column("payer_msisdn_encrypted")
    with op.batch_alter_table("merchants") as batch:
        batch.drop_column("kyc_tier")
