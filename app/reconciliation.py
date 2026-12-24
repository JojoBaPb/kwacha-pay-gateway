"""
Reconciliation, safeguarding and settlement checks.

Every day we compare OUR records with the PROVIDER's statement. Anything that doesn't
match is a "break" that a person must look at:

    missing_internally   the provider moved money we have no record of
    missing_at_provider  we think it succeeded, the provider has no record
    status_mismatch      e.g. we told the merchant "failed" but MTN took the money ("late success")
    amount_mismatch      same transaction, different amounts

Plus three checks from the BoZ E-Money Directives (2023):
    - the ledger balances (trial balance = 0)
    - safeguarding: money held at providers covers everything we owe merchants
    - settlement: merchants must be paid within 2 business days

Run it daily:  python -m app.reconciliation --provider mtn --day 2026-11-13
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import ledger, models, payments, refunds
from app.clock import as_utc
from app.config import settings
from app.database import SessionLocal, engine
from app.money import Money
from app.providers import FAILED, PENDING, SUCCESSFUL, get_provider

# Our statuses in the provider's words
AS_PROVIDER_STATUS = {
    payments.SUCCEEDED: SUCCESSFUL,
    payments.FAILED: FAILED,
    payments.EXPIRED: FAILED,
    payments.PENDING: PENDING,
    payments.CREATED: PENDING,
}


@dataclass
class OurRecord:
    public_id: str
    status: str  # in provider words
    amount_ngwee: int


def _day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    return start, start + timedelta(days=1)


# -------------------------------
# Matching
# -------------------------------
async def _our_records(db: AsyncSession, provider: str, day: date, references: set[str]):
    """Our payments and refunds that the provider listed, plus our successes of that day."""
    start, end = _day_bounds(day)
    found: dict[str, OurRecord] = {}

    payment_rows = await db.scalars(
        select(models.Payment).where(
            models.Payment.provider == provider,
            (models.Payment.provider_reference.in_(references))
            | (
                (models.Payment.status == payments.SUCCEEDED)
                & (models.Payment.completed_at >= start)
                & (models.Payment.completed_at < end)
            ),
        )
    )
    for p in payment_rows:
        found[p.provider_reference] = OurRecord(
            p.public_id, AS_PROVIDER_STATUS[p.status], p.amount_ngwee
        )

    refund_rows = await db.scalars(
        select(models.Refund)
        .join(models.Payment, models.Refund.payment_id == models.Payment.id)
        .where(
            models.Payment.provider == provider,
            (models.Refund.provider_reference.in_(references))
            | (
                (models.Refund.status == refunds.SUCCEEDED)
                & (models.Refund.completed_at >= start)
                & (models.Refund.completed_at < end)
            ),
        )
    )
    for r in refund_rows:
        status = {refunds.SUCCEEDED: SUCCESSFUL, refunds.FAILED: FAILED}.get(r.status, PENDING)
        found[r.provider_reference] = OurRecord(r.public_id, status, r.amount_ngwee)
    return found


async def reconcile(provider: str, day: date) -> models.ReconciliationRun:
    """Compares one day of a provider's statement with our records and saves the result."""
    # 1. What the provider says
    lines = await get_provider(provider).statement(*_day_bounds(day))
    theirs = {line.reference_id: line for line in lines}

    async with SessionLocal() as db:
        # 2. What we say
        ours = await _our_records(db, provider, day, set(theirs))
        run = models.ReconciliationRun(provider=provider, day=day, breaks=[])
        matched = 0

        # 3. Walk through the provider's lines
        for reference, line in theirs.items():
            record = ours.get(reference)
            if record is None:
                if line.status == SUCCESSFUL:  # money moved and we don't know about it
                    run.breaks.append(_break("missing_internally", reference, None, line))
                continue
            if record.status != line.status and line.status != PENDING:
                run.breaks.append(_break("status_mismatch", reference, record, line))
            elif record.amount_ngwee != line.amount_ngwee:
                run.breaks.append(_break("amount_mismatch", reference, record, line))
            else:
                matched += 1

        # 4. Our successes the provider doesn't know about
        for reference, record in ours.items():
            if reference not in theirs and record.status == SUCCESSFUL:
                run.breaks.append(_break("missing_at_provider", reference, record, None))

        # 5. Save the run with a ledger check
        run.matched = matched
        run.breaks_found = len(run.breaks)
        run.trial_balance_ngwee = await ledger.trial_balance(db)
        db.add(run)
        await db.commit()
        await db.refresh(run)
        return run


def _break(kind: str, reference: str, record: OurRecord | None, line) -> models.ReconciliationBreak:
    return models.ReconciliationBreak(
        kind=kind,
        provider_reference=reference,
        our_record=record.public_id if record else None,
        our_status=record.status if record else None,
        provider_status=line.status if line else None,
        our_amount_ngwee=record.amount_ngwee if record else None,
        provider_amount_ngwee=line.amount_ngwee if line else None,
    )


# -------------------------------
# Safeguarding (E-Money Directives 19-21)
# -------------------------------
async def safeguarding(db: AsyncSession) -> dict:
    """
    Money held for us at providers (assets) must always cover what we owe merchants
    (balances + refund holds). If it doesn't, customer money is missing.
    """
    totals = {}
    for kind, pattern in (("held", "provider:%:clearing"), ("owed", "merchant:%")):
        accounts = await db.scalars(
            select(models.LedgerAccount).where(models.LedgerAccount.code.like(pattern))
        )
        total = Money(0)
        for account in accounts:
            total = total + await ledger.balance(db, account.code)
        totals[kind] = total
    gap = totals["held"] - totals["owed"]
    return {
        "held_at_providers": totals["held"].ngwee,
        "owed_to_merchants": totals["owed"].ngwee,
        "surplus": gap.ngwee,
        "ok": gap.ngwee >= 0,
    }


# -------------------------------
# Settlement deadlines (E-Money Directive 31)
# -------------------------------
def add_business_days(start: date, days: int) -> date:
    """Skips weekends and the public holidays in settings (confirm them in the Gazette yearly)."""
    current = start
    while days > 0:
        current += timedelta(days=1)
        if current.weekday() < 5 and current not in settings.public_holidays:
            days -= 1
    return current


async def settlement_report(db: AsyncSession, as_of: date) -> list[dict]:
    """
    For each merchant with money waiting: when the oldest unsettled payment must be paid out.
    (Payouts to merchants' bank accounts aren't built yet, so this shows what's due.)
    """
    report = []
    for merchant in await db.scalars(select(models.Merchant).order_by(models.Merchant.id)):
        owed = await ledger.balance(db, ledger.merchant_balance(merchant.id))
        if not owed.is_positive():
            continue
        oldest = await db.scalar(
            select(func.min(models.Payment.completed_at)).where(
                models.Payment.merchant_id == merchant.id,
                models.Payment.status == payments.SUCCEEDED,
            )
        )
        received = as_utc(oldest).date()
        due = add_business_days(received, settings.settlement_business_days)
        report.append(
            {
                "merchant_id": merchant.public_id,
                "owed": owed.ngwee,
                "owed_display": owed.format(),
                "oldest_payment_day": received.isoformat(),
                "settle_by": due.isoformat(),
                "overdue": as_of > due,
            }
        )
    return report


# -------------------------------
# Command line
# -------------------------------
async def _main(provider: str, day: date) -> None:
    try:
        run = await reconcile(provider, day)
        print(f"{provider} {day}: {run.matched} matched, {run.breaks_found} breaks")
        for item in run.breaks:
            print(f"  BREAK {item.kind}: {item.provider_reference} ({item.our_record})")
        if run.trial_balance_ngwee != 0:
            print(f"  LEDGER DOES NOT BALANCE: {run.trial_balance_ngwee} ngwee")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="python -m app.reconciliation")
    parser.add_argument("--provider", default="mtn")
    parser.add_argument("--day", default=(date.today() - timedelta(days=1)).isoformat())
    args = parser.parse_args()
    asyncio.run(_main(args.provider, date.fromisoformat(args.day)))
