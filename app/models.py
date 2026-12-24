from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.orm import Mapped, WriteOnlyMapped, mapped_column, relationship

from app import crypto
from app.database import Base

# SQLite only auto-numbers a primary key when its type is exactly INTEGER,
# so we use BIGINT on PostgreSQL and INTEGER on SQLite.
BigIntId = BigInteger().with_variant(Integer(), "sqlite")


# -------------------------------
# Ledger
# -------------------------------
class LedgerAccount(Base):
    """A bucket of money, e.g. a merchant's balance or the fees we've earned."""

    __tablename__ = "ledger_accounts"

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    code: Mapped[str] = mapped_column(String(100), unique=True)  # e.g. "merchant:7:balance"
    name: Mapped[str] = mapped_column(String(200))
    type: Mapped[str] = mapped_column(String(20))  # asset, liability, revenue, expense
    currency: Mapped[str] = mapped_column(String(3), server_default="ZMW")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class JournalEntry(Base):
    """One money movement. Its postings always add up to 0."""

    __tablename__ = "journal_entries"
    # The same event can never be booked twice
    __table_args__ = (UniqueConstraint("kind", "reference", name="uq_journal_kind_reference"),)

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    kind: Mapped[str] = mapped_column(String(50))  # e.g. "payment_succeeded"
    reference: Mapped[str] = mapped_column(String(100))  # e.g. "pay_8f3k2"
    description: Mapped[str] = mapped_column(String(500), server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    postings: Mapped[list["Posting"]] = relationship(back_populates="entry")


class Posting(Base):
    """One line of an entry: + for a debit, - for a credit, in ngwee."""

    __tablename__ = "postings"

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    entry_id: Mapped[int] = mapped_column(BigIntId, ForeignKey("journal_entries.id"), index=True)
    account_id: Mapped[int] = mapped_column(BigIntId, ForeignKey("ledger_accounts.id"), index=True)
    amount_ngwee: Mapped[int] = mapped_column(BigInteger)

    entry: Mapped[JournalEntry] = relationship(back_populates="postings")


# -------------------------------
# Merchants
# -------------------------------
class Merchant(Base):
    """A business that collects payments through the gateway."""

    __tablename__ = "merchants"

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(40), unique=True)  # e.g. "mer_3kV9xQ2..."
    name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(254))
    status: Mapped[str] = mapped_column(String(20), server_default="active")  # active, suspended
    kyc_tier: Mapped[str] = mapped_column(
        String(20), server_default="basic"
    )  # basic, standard, enhanced
    fee_basis_points: Mapped[int] = mapped_column(Integer)  # 250 = 2.5%
    webhook_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    webhook_secret: Mapped[str | None] = mapped_column(String(100), nullable=True)  # whsec_...
    # Bumped every time money is set aside from the balance (optimistic locking)
    balance_version: Mapped[int] = mapped_column(Integer, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    api_keys: Mapped[list["ApiKey"]] = relationship(back_populates="merchant")


class ApiKey(Base):
    """A merchant's API key. Only its fingerprint is stored, never the key itself."""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(40), unique=True)  # e.g. "key_..."
    merchant_id: Mapped[int] = mapped_column(BigIntId, ForeignKey("merchants.id"), index=True)
    prefix: Mapped[str] = mapped_column(String(20))  # e.g. "kp_test_Ab3d" (safe to display)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)  # Looked up on every request
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    merchant: Mapped[Merchant] = relationship(back_populates="api_keys")


# -------------------------------
# Payments
# -------------------------------
class Payment(Base):
    """A request for a customer to pay a merchant from their mobile-money wallet."""

    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(40), unique=True)  # e.g. "pay_..."
    merchant_id: Mapped[int] = mapped_column(BigIntId, ForeignKey("merchants.id"), index=True)

    amount_ngwee: Mapped[int] = mapped_column(BigInteger)
    fee_ngwee: Mapped[int] = mapped_column(BigInteger)  # Quoted (and shown) when created
    currency: Mapped[str] = mapped_column(String(3), server_default="ZMW")

    # Customer's phone: encrypted at rest + a keyed fingerprint for lookups (see app/crypto.py)
    payer_msisdn_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    payer_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    personal_data_erased_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    provider: Mapped[str] = mapped_column(String(20))  # mtn, airtel, zamtel
    merchant_reference: Mapped[str] = mapped_column(String(64))  # The merchant's order number
    description: Mapped[str] = mapped_column(String(128))  # Shown to the customer

    status: Mapped[str] = mapped_column(String(20), index=True)
    # Optimistic locking: every UPDATE also checks "WHERE version = <the version I read>".
    # If someone else changed the row first, SQLAlchemy raises StaleDataError instead of
    # silently overwriting their change (SQLite has no row locks, so we need this).
    version: Mapped[int] = mapped_column(Integer, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    failure_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Our ID for this request at the provider (MTN's X-Reference-Id). Chosen when the payment is
    # created, so every retry reuses it and the provider can spot duplicates.
    provider_reference: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    provider_receipt: Mapped[str | None] = mapped_column(String(64), nullable=True)  # Their ID

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # lazy="selectin": events are loaded together with the payment (async can't lazy-load later)
    events: Mapped[list["PaymentEvent"]] = relationship(
        back_populates="payment", order_by="PaymentEvent.id", lazy="selectin"
    )
    # Webhook events waiting to be sent; saved in the same transaction as the status change
    # write_only: we only ever ADD events here, never load the whole list
    outbox_events: WriteOnlyMapped["OutboxEvent"] = relationship()
    refunds: Mapped[list["Refund"]] = relationship(
        back_populates="payment", order_by="Refund.id", lazy="selectin"
    )

    @property
    def payer_msisdn(self) -> str | None:
        """The phone number in plain text (decrypted only when needed)."""
        if self.payer_msisdn_encrypted is None:
            return None  # Erased after the retention period
        return crypto.decrypt(self.payer_msisdn_encrypted)

    @payer_msisdn.setter
    def payer_msisdn(self, digits: str) -> None:
        self.payer_msisdn_encrypted = crypto.encrypt(digits)
        self.payer_hash = crypto.fingerprint(digits)


class PaymentEvent(Base):
    """Audit trail: one row for every status change of a payment."""

    __tablename__ = "payment_events"

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    payment_id: Mapped[int] = mapped_column(BigIntId, ForeignKey("payments.id"), index=True)
    from_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    to_status: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    payment: Mapped[Payment] = relationship(back_populates="events")


# -------------------------------
# Idempotency
# -------------------------------
class IdempotencyKey(Base):
    """Remembers each POST a merchant made, so a retry replays the first answer."""

    __tablename__ = "idempotency_keys"
    __table_args__ = (UniqueConstraint("merchant_id", "key", name="uq_idempotency_merchant_key"),)

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    merchant_id: Mapped[int] = mapped_column(BigIntId, ForeignKey("merchants.id"))
    key: Mapped[str] = mapped_column(String(255))
    request_fingerprint: Mapped[str] = mapped_column(String(64))  # SHA-256 of the request
    status: Mapped[str] = mapped_column(String(20))  # in_progress, completed
    response_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    locked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


# -------------------------------
# Provider simulator ("pretend this is MTN's database")
# -------------------------------
class SimTransaction(Base):
    """
    A request-to-pay as the simulated provider sees it. The gateway never reads this
    table directly: it only talks to the simulator through the provider interface.
    """

    __tablename__ = "sim_transactions"

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    provider: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(20), server_default="collection")  # or "refund"
    reference_id: Mapped[str] = mapped_column(String(64), unique=True)  # MTN's X-Reference-Id
    external_id: Mapped[str] = mapped_column(String(64))  # Our payment ID
    msisdn: Mapped[str] = mapped_column(String(12))
    amount_ngwee: Mapped[int] = mapped_column(BigInteger)
    scenario: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(20))  # PENDING, SUCCESSFUL, FAILED
    reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    financial_transaction_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    callback_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    callbacks_to_send: Mapped[int] = mapped_column(Integer, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decide_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


# -------------------------------
# Webhook outbox
# -------------------------------
class OutboxEvent(Base):
    """
    A webhook waiting to be sent to a merchant (transactional outbox).
    Written in the SAME transaction as the change it describes; the worker delivers it later.
    """

    __tablename__ = "outbox_events"

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(40), unique=True)  # evt_... (= webhook-id)
    merchant_id: Mapped[int] = mapped_column(BigIntId, ForeignKey("merchants.id"), index=True)
    payment_id: Mapped[int | None] = mapped_column(
        BigIntId, ForeignKey("payments.id"), nullable=True, index=True
    )
    type: Mapped[str] = mapped_column(String(50))  # e.g. payment.succeeded
    payload: Mapped[str] = mapped_column(Text)  # JSON body, exactly as it will be sent
    status: Mapped[str] = mapped_column(String(20), server_default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    last_error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# -------------------------------
# Refunds
# -------------------------------
class Refund(Base):
    """Money sent back to the customer for (part of) a succeeded payment."""

    __tablename__ = "refunds"

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(40), unique=True)  # e.g. "ref_..."
    payment_id: Mapped[int] = mapped_column(BigIntId, ForeignKey("payments.id"), index=True)
    merchant_id: Mapped[int] = mapped_column(BigIntId, ForeignKey("merchants.id"), index=True)
    amount_ngwee: Mapped[int] = mapped_column(BigInteger)
    reason: Mapped[str] = mapped_column(String(200), server_default="")
    # created, pending, succeeded, failed
    status: Mapped[str] = mapped_column(String(20), index=True)
    version: Mapped[int] = mapped_column(Integer, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    failure_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_reference: Mapped[str] = mapped_column(String(64), unique=True)
    provider_receipt: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    payment: Mapped[Payment] = relationship(back_populates="refunds", lazy="selectin")


# -------------------------------
# Reconciliation
# -------------------------------
class ReconciliationRun(Base):
    """One comparison of our records with a provider's statement for one day."""

    __tablename__ = "reconciliation_runs"

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    provider: Mapped[str] = mapped_column(String(20))
    day: Mapped[date] = mapped_column(Date)
    matched: Mapped[int] = mapped_column(Integer, server_default="0")
    breaks_found: Mapped[int] = mapped_column(Integer, server_default="0")
    trial_balance_ngwee: Mapped[int] = mapped_column(BigInteger, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    breaks: Mapped[list["ReconciliationBreak"]] = relationship(
        back_populates="run", order_by="ReconciliationBreak.id", lazy="selectin"
    )


class ReconciliationBreak(Base):
    """A difference between our records and the provider's, waiting for a human to resolve."""

    __tablename__ = "reconciliation_breaks"

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    run_id: Mapped[int] = mapped_column(BigIntId, ForeignKey("reconciliation_runs.id"), index=True)
    kind: Mapped[str] = mapped_column(String(30))  # missing_internally, status_mismatch...
    provider_reference: Mapped[str] = mapped_column(String(64))
    our_record: Mapped[str | None] = mapped_column(String(40), nullable=True)  # pay_... / ref_...
    our_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    provider_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    our_amount_ngwee: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    provider_amount_ngwee: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    resolved: Mapped[bool] = mapped_column(Boolean, server_default=false())
    resolution_note: Mapped[str | None] = mapped_column(String(500), nullable=True)

    run: Mapped[ReconciliationRun] = relationship(back_populates="breaks")


# -------------------------------
# Compliance
# -------------------------------
class ComplianceFlag(Base):
    """
    Something a compliance officer must review (e.g. a possible FIC report).
    Only the operator sees these: telling the customer or merchant would be "tipping off".
    """

    __tablename__ = "compliance_flags"

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    kind: Mapped[str] = mapped_column(String(40))  # large_transaction, possible_structuring
    payment_id: Mapped[int] = mapped_column(BigIntId, ForeignKey("payments.id"), index=True)
    merchant_id: Mapped[int] = mapped_column(BigIntId, ForeignKey("merchants.id"), index=True)
    payer_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    details: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(20), server_default="open", index=True)
    review_by: Mapped[date] = mapped_column(Date)  # FIC: report within 3 working days
    review_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AuditLog(Base):
    """Who did what, when. Append-only."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigIntId, primary_key=True)
    actor: Mapped[str] = mapped_column(String(100))  # e.g. "admin"
    action: Mapped[str] = mapped_column(String(100))  # e.g. "merchant.suspended"
    target: Mapped[str] = mapped_column(String(100))  # e.g. "mer_..."
    details: Mapped[str] = mapped_column(Text, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
