"""
Double-entry ledger.

Every movement of money is a journal entry with at least two postings:
debits on one side, credits on the other, and they must add up to the same amount.
Entries are never edited or deleted. Mistakes are fixed with a new, reversing entry.

Postings store signed ngwee: debit = positive, credit = negative.
So the postings of every entry add up to exactly 0.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import event, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.money import Money

# -------------------------------
# Account types
# -------------------------------
ASSET = "asset"  # What we have or are owed (e.g. money held at MTN)
LIABILITY = "liability"  # What we owe others (e.g. a merchant's balance)
REVENUE = "revenue"  # What we earn (e.g. fees)
EXPENSE = "expense"  # What we spend

DEBIT_NORMAL = {ASSET, EXPENSE}  # These grow with debits
CREDIT_NORMAL = {LIABILITY, REVENUE}  # These grow with credits

# -------------------------------
# Standard accounts
# -------------------------------
PLATFORM_FEES = "platform:fees"


def provider_clearing(provider: str) -> str:
    """Money the provider (MTN, Airtel...) has collected for us but not yet paid out."""
    return f"provider:{provider}:clearing"


def merchant_balance(merchant_id: int) -> str:
    """Money we owe a merchant."""
    return f"merchant:{merchant_id}:balance"


def merchant_refund_hold(merchant_id: int) -> str:
    """Money set aside for refunds that are on their way back to customers."""
    return f"merchant:{merchant_id}:refund_hold"


class LedgerError(ValueError):
    """Raised when an entry breaks the double-entry rules."""


class AlreadyPosted(LedgerError):
    """Raised when the same (kind, reference) entry is posted twice."""


# -------------------------------
# Building an entry
# -------------------------------
@dataclass
class JournalDraft:
    """
    An entry that hasn't been saved yet. Add debits and credits, then post() it.
    """

    kind: str  # e.g. "payment_succeeded"
    reference: str  # e.g. "pay_8f3k2"; (kind, reference) is unique
    description: str = ""
    lines: list[tuple[str, int]] = field(default_factory=list)

    def debit(self, account_code: str, amount: Money) -> JournalDraft:
        self._check_amount(amount)
        self.lines.append((account_code, amount.ngwee))
        return self

    def credit(self, account_code: str, amount: Money) -> JournalDraft:
        self._check_amount(amount)
        self.lines.append((account_code, -amount.ngwee))
        return self

    def validate(self) -> None:
        """Checks the double-entry rules before anything touches the database."""
        if len(self.lines) < 2:
            raise LedgerError("An entry needs at least one debit and one credit")
        if sum(amount for _, amount in self.lines) != 0:
            raise LedgerError("Debits and credits don't balance")
        if not any(amount > 0 for _, amount in self.lines) or not any(
            amount < 0 for _, amount in self.lines
        ):
            raise LedgerError("An entry needs at least one debit and one credit")

    @staticmethod
    def _check_amount(amount: Money) -> None:
        if not amount.is_positive():
            raise LedgerError("Posting amounts must be positive (use debit or credit for the sign)")


# -------------------------------
# Accounts
# -------------------------------
async def ensure_account(
    db: AsyncSession, code: str, account_type: str, name: str = ""
) -> models.LedgerAccount:
    """Gets an account by code, or creates it the first time it's needed."""
    if account_type not in DEBIT_NORMAL | CREDIT_NORMAL:
        raise LedgerError(f"Unknown account type: {account_type}")
    account = await db.scalar(select(models.LedgerAccount).where(models.LedgerAccount.code == code))
    if account is None:
        account = models.LedgerAccount(code=code, type=account_type, name=name or code)
        db.add(account)
        await db.flush()  # Gives the account its id without committing
    return account


# -------------------------------
# Posting
# -------------------------------
async def post(db: AsyncSession, draft: JournalDraft) -> models.JournalEntry:
    """
    Saves a balanced entry and its postings.

    Doesn't commit: the caller commits, so the ledger entry and the change that caused it
    (e.g. a payment becoming "succeeded") are saved together or not at all.
    """
    # 1. Check the rules
    draft.validate()

    # 2. Refuse to book the same event twice
    already = await db.scalar(
        select(models.JournalEntry.id).where(
            models.JournalEntry.kind == draft.kind,
            models.JournalEntry.reference == draft.reference,
        )
    )
    if already is not None:
        raise AlreadyPosted(f"{draft.kind} {draft.reference} is already in the ledger")

    # 3. Look up every account (they must already exist)
    codes = {code for code, _ in draft.lines}
    accounts = {
        account.code: account
        for account in await db.scalars(
            select(models.LedgerAccount).where(models.LedgerAccount.code.in_(codes))
        )
    }
    missing = codes - accounts.keys()
    if missing:
        raise LedgerError(f"Unknown accounts: {sorted(missing)}")

    # 4. Save the entry and its postings
    entry = models.JournalEntry(
        kind=draft.kind, reference=draft.reference, description=draft.description
    )
    entry.postings = [
        models.Posting(account_id=accounts[code].id, amount_ngwee=amount)
        for code, amount in draft.lines
    ]
    db.add(entry)
    try:
        await db.flush()
    except IntegrityError:
        # Two requests passed step 2 at the same moment. The unique constraint stopped
        # the second one, so the WHOLE transaction is cancelled (safe for money).
        await db.rollback()
        raise AlreadyPosted(f"{draft.kind} {draft.reference} is already in the ledger") from None
    return entry


# -------------------------------
# Reading balances
# -------------------------------
async def balance(db: AsyncSession, account_code: str) -> Money:
    """
    Balance of one account in its natural direction:
    assets count debits as +, liabilities and revenue count credits as +.
    """
    account = await db.scalar(
        select(models.LedgerAccount).where(models.LedgerAccount.code == account_code)
    )
    if account is None:
        raise LedgerError(f"Unknown account: {account_code}")
    total = await db.scalar(
        select(func.coalesce(func.sum(models.Posting.amount_ngwee), 0)).where(
            models.Posting.account_id == account.id
        )
    )
    return Money(int(total) if account.type in DEBIT_NORMAL else -int(total))


async def trial_balance(db: AsyncSession) -> int:
    """Sum of every posting ever made. Must always be exactly 0."""
    total = await db.scalar(select(func.coalesce(func.sum(models.Posting.amount_ngwee), 0)))
    return int(total)


# -------------------------------
# Immutability guard
# -------------------------------
@event.listens_for(models.Posting, "before_update")
@event.listens_for(models.Posting, "before_delete")
@event.listens_for(models.JournalEntry, "before_update")
@event.listens_for(models.JournalEntry, "before_delete")
def _ledger_is_append_only(_mapper, _connection, target):
    raise LedgerError(
        f"{type(target).__name__} rows are append-only. Post a reversing entry instead."
    )
