"""
Refunds: sending (part of) a succeeded payment back to the customer.

    created --> pending --> succeeded
       |           |-----> failed
       |-----------------> failed

The money moves through a "hold" so two refunds at the same time can't spend the same balance:

    1. create   debit merchant balance -> credit refund hold      (money set aside)
    2. success  debit refund hold      -> credit provider clearing (money leaves through MTN)
    2. failure  debit refund hold      -> credit merchant balance  (money goes back)

Our fee is not returned (the same policy Stripe uses), so a refund costs the merchant the
refunded amount only.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from app import clock, ledger, models, outbox, payments, security
from app.database import SessionLocal
from app.money import Money
from app.phones import Msisdn
from app.providers import FAILED as PROVIDER_FAILED
from app.providers import SUCCESSFUL as PROVIDER_SUCCESSFUL
from app.providers import ProviderRejected, ProviderUnavailable, get_provider

log = logging.getLogger(__name__)

# -------------------------------
# States
# -------------------------------
CREATED = "created"
PENDING = "pending"
SUCCEEDED = "succeeded"
FAILED = "failed"

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    CREATED: {PENDING, FAILED},
    PENDING: {SUCCEEDED, FAILED},
    SUCCEEDED: set(),
    FAILED: set(),
}


class RefundRejected(ValueError):
    """The refund isn't allowed (payment not succeeded, too much, balance too low...)."""


class RefundConflict(RuntimeError):
    """Another refund changed the balance at the same moment. Retrying is safe."""


def webhook_data(refund: models.Refund) -> dict:
    return {
        "id": refund.public_id,
        "payment_id": refund.payment.public_id,
        "status": refund.status,
        "amount": refund.amount_ngwee,
        "reason": refund.reason,
        "failure_reason": refund.failure_reason,
        "provider_receipt": refund.provider_receipt,
    }


def transition(refund: models.Refund, to_status: str, reason: str | None = None) -> None:
    """The only place a refund's status changes."""
    if to_status not in ALLOWED_TRANSITIONS[refund.status]:
        raise payments.InvalidTransition(f"A {refund.status} refund can't become {to_status}")
    refund.status = to_status
    if to_status == FAILED:
        refund.failure_reason = reason
    if to_status in (SUCCEEDED, FAILED):
        refund.completed_at = clock.utcnow()
        outbox.queue(refund.payment, f"refund.{to_status}", webhook_data(refund))


def refundable(payment: models.Payment) -> Money:
    """What can still be refunded: the amount minus refunds that haven't failed."""
    used = sum(r.amount_ngwee for r in payment.refunds if r.status != FAILED)
    return Money(payment.amount_ngwee - used)


# -------------------------------
# 1. Create (and put the money on hold)
# -------------------------------
async def create_refund(
    db: AsyncSession,
    merchant: models.Merchant,
    payment: models.Payment,
    amount: Money | None,
    reason: str,
) -> models.Refund:
    """Adds a refund and its hold entry. Doesn't commit (the idempotency layer commits)."""
    # 1. Lock the merchant row (PostgreSQL) and remember its balance version.
    #    SQLite ignores FOR UPDATE, so the version check in step 5 is what really protects us.
    version = await db.scalar(
        select(models.Merchant.balance_version)
        .where(models.Merchant.id == merchant.id)
        .with_for_update()
    )

    # 2. Check the rules
    if payment.status != payments.SUCCEEDED:
        raise RefundRejected("Only succeeded payments can be refunded")
    remaining = refundable(payment)
    amount = remaining if amount is None else amount
    if not amount.is_positive():
        raise RefundRejected("Nothing left to refund on this payment")
    if amount > remaining:
        raise RefundRejected(f"Only {remaining} of this payment can still be refunded")
    balance_account = ledger.merchant_balance(merchant.id)
    if await ledger.balance(db, balance_account) < amount:
        raise RefundRejected("Your balance is too low for this refund")

    # 3. Create the refund
    refund = models.Refund(
        public_id=security.new_public_id("ref"),
        payment=payment,
        merchant_id=merchant.id,
        amount_ngwee=amount.ngwee,
        reason=reason,
        status=CREATED,
        provider_reference=str(uuid.uuid4()),
    )
    db.add(refund)

    # 4. Put the money on hold
    hold = ledger.merchant_refund_hold(merchant.id)
    await ledger.ensure_account(db, hold, ledger.LIABILITY, "Refunds on their way to customers")
    await ledger.post(
        db,
        ledger.JournalDraft("refund_reserved", refund.public_id, f"Hold for refund of {amount}")
        .debit(balance_account, amount)
        .credit(hold, amount),
    )
    # 5. Compare-and-swap: only succeeds if nobody else set money aside since step 1
    swapped = await db.execute(
        update(models.Merchant)
        .where(models.Merchant.id == merchant.id, models.Merchant.balance_version == version)
        .values(balance_version=version + 1)
    )
    if swapped.rowcount != 1:
        raise RefundConflict("Another refund changed your balance at the same moment")

    await db.flush()
    await db.refresh(refund)
    return refund


async def _commit_unless_stale(db: AsyncSession, public_id: str) -> None:
    """Same idea as collection.commit_unless_stale: if someone else won, undo our work."""
    try:
        await db.commit()
    except StaleDataError:
        await db.rollback()
        log.info("Refund %s was changed by someone else first; skipping", public_id)


async def _lock_refund(db: AsyncSession, public_id: str) -> models.Refund | None:
    return await db.scalar(
        select(models.Refund)
        .where(models.Refund.public_id == public_id)
        .with_for_update(skip_locked=True)
    )


# -------------------------------
# 2. Submit
# -------------------------------
async def submit_refund(public_id: str) -> None:
    """Asks the provider to send the money back. Safe to call more than once."""
    async with SessionLocal() as db:
        refund = await _lock_refund(db, public_id)
        if refund is None or refund.status != CREATED:
            return
        payment = refund.payment
        try:
            await get_provider(payment.provider).refund(
                reference_id=refund.provider_reference,
                original_reference_id=payment.provider_reference,
                amount=Money(refund.amount_ngwee),
                payee=Msisdn(payment.payer_msisdn),
                external_id=payment.public_id,
                message=f"Refund: {payment.description}"[:128],
            )
        except ProviderRejected as exc:
            log.warning("Provider rejected refund %s: %s", public_id, exc)
            await _fail(db, refund, "PROVIDER_REJECTED")
            return
        except ProviderUnavailable as exc:
            log.warning("Provider unavailable for refund %s: %s", public_id, exc)
            return  # Stays "created"; the worker retries
        transition(refund, PENDING)
        refund.submitted_at = clock.utcnow()
        await _commit_unless_stale(db, public_id)


# -------------------------------
# 3. Confirm and book
# -------------------------------
async def refresh_refund(public_id: str) -> str | None:
    """Asks the provider what happened to a pending refund and books the result."""
    async with SessionLocal() as db:
        refund = await _lock_refund(db, public_id)
        if refund is None:
            return None
        if refund.status != PENDING:
            return refund.status
        try:
            answer = await get_provider(refund.payment.provider).get_refund_status(
                refund.provider_reference
            )
        except (ProviderUnavailable, ProviderRejected) as exc:
            log.warning("Refund status check failed for %s: %s", public_id, exc)
            return refund.status

        if answer.status == PROVIDER_SUCCESSFUL:
            refund.provider_receipt = answer.financial_transaction_id
            amount = Money(refund.amount_ngwee)
            clearing = ledger.provider_clearing(refund.payment.provider)
            await ledger.post(
                db,
                ledger.JournalDraft("refund_succeeded", refund.public_id, f"Refund of {amount}")
                .debit(ledger.merchant_refund_hold(refund.merchant_id), amount)
                .credit(clearing, amount),
            )
            transition(refund, SUCCEEDED)
            await _commit_unless_stale(db, public_id)
        elif answer.status == PROVIDER_FAILED:
            await _fail(db, refund, answer.reason or "FAILED")
        return refund.status


async def _fail(db: AsyncSession, refund: models.Refund, reason: str) -> None:
    """Marks a refund failed and gives the held money back to the merchant."""
    amount = Money(refund.amount_ngwee)
    await ledger.post(
        db,
        ledger.JournalDraft("refund_released", refund.public_id, f"Released hold of {amount}")
        .debit(ledger.merchant_refund_hold(refund.merchant_id), amount)
        .credit(ledger.merchant_balance(refund.merchant_id), amount),
    )
    transition(refund, FAILED, reason)
    await _commit_unless_stale(db, refund.public_id)


async def fail_unsubmittable(public_id: str) -> None:
    """A refund we couldn't send for too long: release the hold."""
    async with SessionLocal() as db:
        refund = await _lock_refund(db, public_id)
        if refund is not None and refund.status == CREATED:
            await _fail(db, refund, "PROVIDER_UNAVAILABLE")
