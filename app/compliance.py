"""
Compliance: limits, AML flags and personal-data retention.

Sources (re-check the figures before any real use):
- BoZ E-Money Directives 2023 + BoZ Circular 01/2020: tiered wallet limits
  (Tier 1 individual wallet: K20,000 per day).
- FIC (Prescribed Threshold) Regulations SI 53/2022: transactions of the kwacha equivalent of
  USD 10,000 or more are reported within 3 working days; watch for transactions split up
  to stay below it ("structuring").
- FIC General Regulations SI 54/2022 and E-Money Directive 40: keep records for 10 years.
- Never tell a customer or merchant that a transaction was flagged ("tipping off" is an offence),
  so flags are only visible to the operator.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import clock, models
from app.config import settings
from app.money import Money

LUSAKA = timezone(timedelta(hours=2), "CAT")  # Zambia is UTC+2 all year (no daylight saving)

# Our own risk policy per merchant tier: maximum collected per Lusaka day (example values)
MERCHANT_DAILY_LIMITS = {
    "basic": Money.from_kwacha(50_000),
    "standard": Money.from_kwacha(500_000),
    "enhanced": Money.from_kwacha(5_000_000),
}
NOT_FAILED = ("created", "pending", "succeeded")


class LimitExceeded(ValueError):
    """The payment would break a transaction limit."""


def lusaka_day_bounds(moment: datetime | None = None) -> tuple[datetime, datetime, date]:
    """Start and end (in UTC) of the Zambian calendar day containing `moment`."""
    local = (moment or clock.utcnow()).astimezone(LUSAKA)
    start = datetime.combine(local.date(), time(0), tzinfo=LUSAKA)
    return start.astimezone(UTC), (start + timedelta(days=1)).astimezone(UTC), local.date()


def large_transaction_threshold() -> Money:
    """USD 10,000 in Kwacha at the configured rate (update the rate daily from BoZ)."""
    kwacha = Decimal(settings.aml_threshold_usd) * settings.usd_to_zmw_rate
    return Money.from_kwacha(kwacha.quantize(Decimal("0.01")))  # Whole ngwee


# -------------------------------
# Limits (checked BEFORE a payment is created)
# -------------------------------
async def check_limits(
    db: AsyncSession, merchant: models.Merchant, amount: Money, payer_hash: str
) -> None:
    payer_limit = Money(settings.payer_daily_limit_ngwee)
    start, end, _ = lusaka_day_bounds()

    # 1. One payment can't be bigger than a customer's daily limit
    if amount > payer_limit:
        raise LimitExceeded(f"A single payment can't be more than {payer_limit}")

    # 2. The customer's total today
    payer_today = await _total(db, start, end, models.Payment.payer_hash == payer_hash)
    if payer_today + amount > payer_limit:
        raise LimitExceeded(f"This customer's daily limit of {payer_limit} would be exceeded")

    # 3. The merchant's total today, by KYC tier
    merchant_limit = MERCHANT_DAILY_LIMITS[merchant.kyc_tier]
    merchant_today = await _total(db, start, end, models.Payment.merchant_id == merchant.id)
    if merchant_today + amount > merchant_limit:
        raise LimitExceeded(
            f"Your daily limit of {merchant_limit} ({merchant.kyc_tier} tier) would be exceeded"
        )


async def _total(db: AsyncSession, start: datetime, end: datetime, condition) -> Money:
    total = await db.scalar(
        select(func.coalesce(func.sum(models.Payment.amount_ngwee), 0)).where(
            condition,
            models.Payment.status.in_(NOT_FAILED),
            models.Payment.created_at >= start,
            models.Payment.created_at < end,
        )
    )
    return Money(int(total))


# -------------------------------
# AML screening (AFTER a payment succeeds, same transaction)
# -------------------------------
async def screen(db: AsyncSession, payment: models.Payment) -> list[models.ComplianceFlag]:
    """Raises flags for a person to review. Never blocks the payment, never tells the merchant."""
    from app.reconciliation import add_business_days  # (avoids a circular import)

    threshold = large_transaction_threshold()
    start, end, today = lusaka_day_bounds(payment.completed_at)
    report_by = add_business_days(today, 3)  # FIC: report within 3 working days
    flags: list[models.ComplianceFlag] = []

    # 1. Large transaction
    if Money(payment.amount_ngwee) >= threshold:
        flags.append(_flag("large_transaction", payment, f"At least {threshold}", report_by))

    # 2. Structuring: several smaller payments from one customer adding up past the threshold
    elif payment.payer_hash:
        today_payments = list(
            await db.scalars(
                select(models.Payment).where(
                    models.Payment.payer_hash == payment.payer_hash,
                    models.Payment.status == "succeeded",
                    models.Payment.completed_at >= start,
                    models.Payment.completed_at < end,
                )
            )
        )
        total = Money(sum(p.amount_ngwee for p in today_payments))
        already = await db.scalar(
            select(models.ComplianceFlag.id).where(
                models.ComplianceFlag.kind == "possible_structuring",
                models.ComplianceFlag.payer_hash == payment.payer_hash,
                models.ComplianceFlag.created_at >= start,
            )
        )
        if len(today_payments) > 1 and total >= threshold and already is None:
            details = f"{len(today_payments)} payments today totalling {total}"
            flags.append(_flag("possible_structuring", payment, details, report_by))

    for flag in flags:
        db.add(flag)
    return flags


def _flag(kind: str, payment: models.Payment, details: str, due: date) -> models.ComplianceFlag:
    return models.ComplianceFlag(
        kind=kind,
        payment_id=payment.id,
        merchant_id=payment.merchant_id,
        payer_hash=payment.payer_hash,
        details=details,
        status="open",
        review_by=due,
    )


# -------------------------------
# Retention (Data Protection Act + 10-year AML record keeping)
# -------------------------------
def retention_cutoff() -> datetime:
    return clock.utcnow() - timedelta(days=365 * settings.record_retention_years)


async def erase_personal_data(db: AsyncSession, payer_hash: str | None = None) -> int:
    """
    Removes the customer's phone number from payments older than the retention period.
    The money records stay (amounts, dates, references): the ledger must never change.
    Returns how many payments were pseudonymised.
    """
    query = select(models.Payment).where(
        models.Payment.payer_msisdn_encrypted.is_not(None),
        models.Payment.created_at < retention_cutoff(),
    )
    if payer_hash is not None:
        query = query.where(models.Payment.payer_hash == payer_hash)
    erased = 0
    for payment in await db.scalars(query):
        payment.payer_msisdn_encrypted = None
        payment.payer_hash = None
        payment.personal_data_erased_at = clock.utcnow()
        erased += 1
    return erased
