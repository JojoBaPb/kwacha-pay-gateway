import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import ledger, models
from app.database import SessionLocal
from app.ledger import JournalDraft, LedgerError
from app.money import Money

MTN = ledger.provider_clearing("mtn")
SHOP = ledger.merchant_balance(1)


@pytest.fixture
async def db(fresh_database):
    async with SessionLocal() as session:
        await ledger.ensure_account(session, MTN, ledger.ASSET)
        await ledger.ensure_account(session, SHOP, ledger.LIABILITY)
        await ledger.ensure_account(session, ledger.PLATFORM_FEES, ledger.REVENUE)
        await session.commit()
        yield session


def k100_payment(reference="pay_1"):
    """K100 paid by a customer: K97.50 for the shop, K2.50 fee for us."""
    return (
        JournalDraft("payment_succeeded", reference, "K100 from customer")
        .debit(MTN, Money(10_000))
        .credit(SHOP, Money(9_750))
        .credit(ledger.PLATFORM_FEES, Money(250))
    )


# -------------------------------
# The double-entry rules
# -------------------------------


async def test_a_balanced_entry_is_saved_with_its_postings(db):
    entry = await ledger.post(db, k100_payment())
    await db.commit()

    assert len(entry.postings) == 3
    assert sum(p.amount_ngwee for p in entry.postings) == 0


async def test_unbalanced_entries_are_refused(db):
    draft = JournalDraft("oops", "x").debit(MTN, Money(100)).credit(SHOP, Money(99))
    with pytest.raises(LedgerError, match="balance"):
        await ledger.post(db, draft)


async def test_an_entry_needs_both_sides(db):
    with pytest.raises(LedgerError):
        JournalDraft("oops", "x").debit(MTN, Money(100)).validate()


@pytest.mark.parametrize("bad", [Money(0), Money(-100)])
async def test_amounts_must_be_positive(bad):
    with pytest.raises(LedgerError):
        JournalDraft("oops", "x").debit(MTN, bad)


async def test_unknown_accounts_are_refused(db):
    draft = JournalDraft("oops", "x").debit("made:up", Money(1)).credit(SHOP, Money(1))
    with pytest.raises(LedgerError, match="Unknown accounts"):
        await ledger.post(db, draft)


async def test_the_same_event_can_never_be_booked_twice(db):
    await ledger.post(db, k100_payment("pay_1"))
    await db.commit()

    with pytest.raises(ledger.AlreadyPosted):
        await ledger.post(db, k100_payment("pay_1"))

    # The first entry is still there, and the books still balance
    assert await ledger.balance(db, SHOP) == Money(9_750)
    assert await ledger.trial_balance(db) == 0


# -------------------------------
# Balances
# -------------------------------


async def test_balances_use_each_accounts_natural_direction(db):
    await ledger.post(db, k100_payment("pay_1"))
    await ledger.post(db, k100_payment("pay_2"))
    await db.commit()

    assert await ledger.balance(db, MTN) == Money(20_000)  # asset: debits are +
    assert await ledger.balance(db, SHOP) == Money(19_500)  # liability: credits are +
    assert await ledger.balance(db, ledger.PLATFORM_FEES) == Money(500)


async def test_a_refund_reduces_what_we_owe_the_shop(db):
    await ledger.post(db, k100_payment("pay_1"))
    refund = (
        JournalDraft("refund_succeeded", "ref_1")
        .debit(SHOP, Money(4_000))
        .credit(MTN, Money(4_000))
    )
    await ledger.post(db, refund)
    await db.commit()

    assert await ledger.balance(db, SHOP) == Money(5_750)
    assert await ledger.balance(db, MTN) == Money(6_000)


async def test_trial_balance_is_zero_after_many_entries(db):
    for n in range(25):
        await ledger.post(db, k100_payment(f"pay_{n}"))
    await db.commit()
    assert await ledger.trial_balance(db) == 0


# -------------------------------
# Append-only
# -------------------------------


async def test_postings_cannot_be_edited(db):
    await ledger.post(db, k100_payment())
    await db.commit()

    posting = await db.scalar(select(models.Posting).limit(1))
    posting.amount_ngwee = 1
    with pytest.raises(LedgerError, match="append-only"):
        await db.flush()


async def test_entries_cannot_be_deleted(db):
    entry = await ledger.post(db, k100_payment())
    await db.commit()

    await db.delete(entry)
    with pytest.raises(LedgerError, match="append-only"):
        await db.flush()


async def test_accounts_are_created_once(db):
    first = await ledger.ensure_account(db, "merchant:2:balance", ledger.LIABILITY)
    again = await ledger.ensure_account(db, "merchant:2:balance", ledger.LIABILITY)
    assert first.id == again.id


async def test_the_database_itself_refuses_duplicate_entries(db):
    # Even if two requests slip past the code check at the same moment,
    # the unique constraint on (kind, reference) stops the second one.
    db.add(models.JournalEntry(kind="payment_succeeded", reference="pay_9"))
    await db.commit()

    db.add(models.JournalEntry(kind="payment_succeeded", reference="pay_9"))
    with pytest.raises(IntegrityError):
        await db.flush()
