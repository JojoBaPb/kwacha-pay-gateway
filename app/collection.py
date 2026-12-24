"""
Collecting a payment, end to end:

1. submit_payment()   sends the "approve this payment" prompt to the customer's phone
2. refresh_payment()  asks the provider for the REAL status (callbacks and polling both use it)
3. book_payment()     records a successful payment in the ledger, in the same transaction

Every function here is safe to call more than once: it looks at the payment's status first,
and the provider de-duplicates on our provider_reference.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from app import clock, compliance, ledger, models, payments
from app.clock import as_utc
from app.config import settings
from app.database import SessionLocal
from app.money import Money
from app.phones import Msisdn
from app.providers import (
    FAILED,
    SUCCESSFUL,
    ProviderRejected,
    ProviderUnavailable,
    get_provider,
)

log = logging.getLogger(__name__)

APPROVAL_WINDOW = timedelta(minutes=5)  # MTN: debits must be approved within 5 minutes
GIVE_UP_AFTER = APPROVAL_WINDOW + timedelta(minutes=1)  # A little extra for slow providers


def callback_url_for(payment: models.Payment) -> str:
    """
    MTN callbacks don't include the reference we sent, so our payment ID goes in the URL.
    """
    base = settings.base_url.rstrip("/")
    return f"{base}/v1/providers/{payment.provider}/callbacks/{payment.public_id}"


async def _lock_payment(db: AsyncSession, public_id: str) -> models.Payment | None:
    """
    Loads a payment and locks its row until commit (PostgreSQL FOR UPDATE).
    skip_locked: if another worker is busy with it, skip it instead of waiting.
    SQLite ignores FOR UPDATE (it only allows one writer at a time anyway).
    """
    return await db.scalar(
        select(models.Payment)
        .where(models.Payment.public_id == public_id)
        .with_for_update(skip_locked=True)
    )


async def commit_unless_stale(db: AsyncSession, public_id: str) -> bool:
    """
    Commits, unless another worker changed this payment since we read it (StaleDataError).
    Then everything we did is rolled back: they got there first, so there's nothing to do.
    """
    try:
        await db.commit()
        return True
    except StaleDataError:
        await db.rollback()
        log.info("Payment %s was changed by someone else first; skipping", public_id)
        return False


# -------------------------------
# 1. Submit
# -------------------------------
async def submit_payment(public_id: str) -> None:
    """Sends the prompt to the customer's phone. Does nothing if it was already sent."""
    async with SessionLocal() as db:
        payment = await _lock_payment(db, public_id)
        if payment is None or payment.status != payments.CREATED:
            return

        provider = get_provider(payment.provider)
        try:
            await provider.request_to_pay(
                reference_id=payment.provider_reference,
                amount=Money(payment.amount_ngwee),
                payer=Msisdn(payment.payer_msisdn),
                external_id=payment.public_id,
                message=payment.description,
                callback_url=callback_url_for(payment),
            )
        except ProviderRejected as exc:
            payments.transition(payment, payments.FAILED, "PROVIDER_REJECTED")
            log.warning("Provider rejected %s: %s", public_id, exc)
            await commit_unless_stale(db, public_id)
            return
        except ProviderUnavailable as exc:
            # Stays "created". The worker retries with the SAME provider_reference.
            log.warning("Provider unavailable for %s: %s", public_id, exc)
            return

        payments.transition(payment, payments.PENDING, "prompt sent to customer")
        payment.submitted_at = clock.utcnow()
        await commit_unless_stale(db, public_id)


# -------------------------------
# 2. Confirm (callbacks + polling)
# -------------------------------
async def refresh_payment(public_id: str, provider: str | None = None) -> str | None:
    """
    Asks the provider what really happened and applies it.
    Returns the payment's status, or None if the payment doesn't exist.
    """
    async with SessionLocal() as db:
        payment = await _lock_payment(db, public_id)
        if payment is None or (provider is not None and payment.provider != provider):
            return None
        if payment.status != payments.PENDING:
            return payment.status  # Already decided: a duplicate callback changes nothing

        try:
            answer = await get_provider(payment.provider).get_status(payment.provider_reference)
        except (ProviderUnavailable, ProviderRejected) as exc:
            log.warning("Status check failed for %s: %s", public_id, exc)
            return payment.status

        if answer.status == SUCCESSFUL:
            payment.provider_receipt = answer.financial_transaction_id
            payments.transition(payment, payments.SUCCEEDED, "provider confirmed")
            await book_payment(db, payment)
            await compliance.screen(db, payment)  # AML flags, same transaction
        elif answer.status == FAILED:
            payments.transition(payment, payments.FAILED, answer.reason or "FAILED")
        elif clock.utcnow() - as_utc(payment.submitted_at) > GIVE_UP_AFTER:
            payments.transition(payment, payments.EXPIRED, "NO_ANSWER_FROM_PROVIDER")

        # Status change + ledger entry + AML flags are saved together, or not at all
        if not await commit_unless_stale(db, public_id):
            return payments.PENDING  # Someone else is finishing it
        return payment.status


# -------------------------------
# 3. Book
# -------------------------------
async def book_payment(db: AsyncSession, payment: models.Payment) -> None:
    """
    Customer paid K100 with a 2.5% fee:
        debit  provider clearing  K100.00  (MTN now holds K100 for us)
        credit merchant balance    K97.50  (we owe the merchant)
        credit platform fees        K2.50  (our income)
    """
    amount = Money(payment.amount_ngwee)
    fee = Money(payment.fee_ngwee)
    clearing = ledger.provider_clearing(payment.provider)

    await ledger.ensure_account(db, clearing, ledger.ASSET, f"{payment.provider.upper()} clearing")
    await ledger.ensure_account(db, ledger.PLATFORM_FEES, ledger.REVENUE, "Platform fees")

    draft = ledger.JournalDraft(
        "payment_succeeded", payment.public_id, f"{amount} from {payment.provider.upper()}"
    )
    draft.debit(clearing, amount)
    draft.credit(ledger.merchant_balance(payment.merchant_id), amount - fee)
    if fee.is_positive():
        draft.credit(ledger.PLATFORM_FEES, fee)
    await ledger.post(db, draft)
