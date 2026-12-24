from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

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
