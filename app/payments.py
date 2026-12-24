"""
Payments and their state machine.

    created --> pending --> succeeded
       |           |-----> failed
       |           |-----> expired
       |------------------> failed

created   : we saved it, the customer hasn't been asked yet
pending   : the customer's phone got the "approve this payment" prompt
succeeded : the provider confirmed the money moved (final)
failed    : the provider said no, e.g. not enough funds (final)
expired   : nobody answered in time (final)
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import clock, compliance, crypto, models, outbox, security
from app.money import Money
from app.phones import Msisdn

# -------------------------------
# States
# -------------------------------
CREATED = "created"
PENDING = "pending"
SUCCEEDED = "succeeded"
FAILED = "failed"
EXPIRED = "expired"

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    CREATED: {PENDING, FAILED},
    PENDING: {SUCCEEDED, FAILED, EXPIRED},
    SUCCEEDED: set(),  # Final: refunds are separate records, the payment never "un-succeeds"
    FAILED: set(),
    EXPIRED: set(),
}
FINAL_STATES = {state for state, nexts in ALLOWED_TRANSITIONS.items() if not nexts}

SUPPORTED_PROVIDERS = {"mtn", "airtel", "zamtel"}
WEBHOOK_STATES = {PENDING, SUCCEEDED, FAILED, EXPIRED}  # Merchants get a webhook for these


class InvalidTransition(ValueError):
    """Raised when code tries to move a payment along a path that doesn't exist."""


class PaymentRejected(ValueError):
    """Raised when a payment can't be created (bad provider, amount...)."""


# -------------------------------
# State machine
# -------------------------------
def transition(payment: models.Payment, to_status: str, reason: str | None = None) -> None:
    """
    Moves a payment to a new status and records the change.
    The ONLY place a payment's status is allowed to change.
    """
    # 1. Check the move is allowed
    if to_status not in ALLOWED_TRANSITIONS.get(payment.status, set()):
        raise InvalidTransition(f"A {payment.status} payment can't become {to_status}")

    # 2. Record the event (audit trail)
    payment.events.append(
        models.PaymentEvent(from_status=payment.status, to_status=to_status, reason=reason)
    )

    # 3. Apply it
    payment.status = to_status
    if to_status in (FAILED, EXPIRED):
        payment.failure_reason = reason
    if to_status in FINAL_STATES:
        payment.completed_at = clock.utcnow()

    # 4. Queue the webhook in the same transaction (transactional outbox)
    if to_status in WEBHOOK_STATES:
        outbox.queue(payment, f"payment.{to_status}", webhook_data(payment))


def webhook_data(payment: models.Payment) -> dict:
    """What a merchant receives about a payment (no phone number: data minimisation)."""
    return {
        "id": payment.public_id,
        "status": payment.status,
        "amount": payment.amount_ngwee,
        "fee": payment.fee_ngwee,
        "net": payment.amount_ngwee - payment.fee_ngwee,
        "currency": payment.currency,
        "reference": payment.merchant_reference,
        "provider": payment.provider,
        "failure_reason": payment.failure_reason,
        "provider_receipt": payment.provider_receipt,
    }


# -------------------------------
# Creating and reading payments
# -------------------------------
def choose_provider(phone: Msisdn, requested: str | None) -> str:
    """Uses the provider the merchant asked for, or the one the number's prefix belongs to."""
    provider = requested or phone.operator_hint
    if provider not in SUPPORTED_PROVIDERS:
        raise PaymentRejected(f"Mobile money provider {provider!r} is not supported")
    return provider


async def create_payment(
    db: AsyncSession,
    merchant: models.Merchant,
    amount: Money,
    phone: Msisdn,
    merchant_reference: str,
    description: str,
    provider: str | None = None,
) -> models.Payment:
    """
    Checks the limits, then adds a new payment in the "created" state with its fee quoted.
    Doesn't commit: the caller commits it together with the idempotency record.
    """
    # 1. Limits (per payment, per customer per day, per merchant per day)
    try:
        await compliance.check_limits(db, merchant, amount, crypto.fingerprint(phone.digits))
    except compliance.LimitExceeded as exc:
        raise PaymentRejected(str(exc)) from None

    # 2. The payment itself (the phone number is encrypted by the model)
    payment = models.Payment(
        public_id=security.new_public_id("pay"),
        merchant_id=merchant.id,
        amount_ngwee=amount.ngwee,
        fee_ngwee=amount.percentage(merchant.fee_basis_points).ngwee,
        payer_msisdn=phone.digits,
        provider=choose_provider(phone, provider),
        merchant_reference=merchant_reference,
        description=description,
        status=CREATED,
        provider_reference=str(uuid.uuid4()),
        events=[models.PaymentEvent(from_status=None, to_status=CREATED, reason="created")],
    )
    db.add(payment)
    await db.flush()
    await db.refresh(payment)  # Loads created_at and other database defaults
    return payment


async def get_payment(
    db: AsyncSession, merchant: models.Merchant, public_id: str
) -> models.Payment | None:
    """A merchant can only ever see its own payments."""
    return await db.scalar(
        select(models.Payment).where(
            models.Payment.public_id == public_id, models.Payment.merchant_id == merchant.id
        )
    )


async def list_payments(
    db: AsyncSession, merchant: models.Merchant, status: str | None, limit: int
) -> list[models.Payment]:
    """Newest first."""
    query = select(models.Payment).where(models.Payment.merchant_id == merchant.id)
    if status:
        query = query.where(models.Payment.status == status)
    query = query.order_by(models.Payment.id.desc()).limit(limit)
    return list(await db.scalars(query))
