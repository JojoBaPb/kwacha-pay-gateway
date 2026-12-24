"""Add merchant webhook settings and the webhook outbox.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BigIntId = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    op.add_column("merchants", sa.Column("webhook_url", sa.String(500), nullable=True))
    op.add_column("merchants", sa.Column("webhook_secret", sa.String(100), nullable=True))

    op.create_table(
        "outbox_events",
        sa.Column("id", BigIntId, primary_key=True),
        sa.Column("public_id", sa.String(40), nullable=False, unique=True),
        sa.Column("merchant_id", BigIntId, sa.ForeignKey("merchants.id"), nullable=False),
        sa.Column("payment_id", BigIntId, sa.ForeignKey("payments.id"), nullable=True),
        sa.Column("type", sa.String(50), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_error", sa.String(300), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_outbox_events_merchant_id", "outbox_events", ["merchant_id"])
    op.create_index("ix_outbox_events_payment_id", "outbox_events", ["payment_id"])
    op.create_index("ix_outbox_events_status", "outbox_events", ["status"])
    op.create_index("ix_outbox_events_next_attempt_at", "outbox_events", ["next_attempt_at"])


def downgrade() -> None:
    op.drop_index("ix_outbox_events_next_attempt_at", table_name="outbox_events")
    op.drop_index("ix_outbox_events_status", table_name="outbox_events")
    op.drop_index("ix_outbox_events_payment_id", table_name="outbox_events")
    op.drop_index("ix_outbox_events_merchant_id", table_name="outbox_events")
    op.drop_table("outbox_events")
    with op.batch_alter_table("merchants") as batch:
        batch.drop_column("webhook_secret")
        batch.drop_column("webhook_url")
