"""
A pretend mobile-money provider, modelled on MTN MoMo's sandbox behaviour.

The last 4 digits of the payer's number pick what happens (like Stripe's test cards):

    ...0002  FAILED  NOT_ENOUGH_FUNDS
    ...0003  FAILED  APPROVAL_REJECTED            (customer pressed "cancel")
    ...0004  FAILED  COULD_NOT_PERFORM_TRANSACTION (never approved, 5-minute window ran out)
    ...0005  SUCCESSFUL, but the callback is never sent  (you must poll)
    ...0006  SUCCESSFUL, and the callback arrives twice  (you must de-duplicate)
    ...0007  request_to_pay fails with "service unavailable" (retry later)
    ...0008  FAILED  PAYER_NOT_FOUND
    anything else: SUCCESSFUL after the customer "approves" (SIMULATOR_APPROVAL_SECONDS)

Refunds succeed, except to numbers ending in 0009 (FAILED PAYEE_NOT_ALLOWED_TO_RECEIVE).

Like MTN, callbacks are NOT signed: the gateway must confirm every callback by asking get_status().
"""

from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import clock, models
from app.config import settings
from app.database import SessionLocal
from app.money import Money
from app.phones import Msisdn
from app.providers import (
    FAILED,
    PENDING,
    SUCCESSFUL,
    ProviderRejected,
    ProviderStatus,
    ProviderUnavailable,
    StatementLine,
)

APPROVAL_WINDOW = timedelta(minutes=5)  # MTN: debits must be approved within 5 minutes

# last 4 digits -> (scenario, final status, reason, callbacks to send)
SCENARIOS = {
    "0002": ("insufficient_funds", FAILED, "NOT_ENOUGH_FUNDS", 1),
    "0003": ("customer_rejected", FAILED, "APPROVAL_REJECTED", 1),
    "0004": ("never_approved", FAILED, "COULD_NOT_PERFORM_TRANSACTION", 1),
    "0005": ("no_callback", SUCCESSFUL, None, 0),
    "0006": ("duplicate_callback", SUCCESSFUL, None, 2),
    "0007": ("unavailable", None, None, 0),
    "0008": ("payer_not_found", FAILED, "PAYER_NOT_FOUND", 1),
}
DEFAULT_SCENARIO = ("approved", SUCCESSFUL, None, 1)

REFUND_SCENARIOS = {"0009": ("refund_blocked", FAILED, "PAYEE_NOT_ALLOWED_TO_RECEIVE", 0)}
DEFAULT_REFUND_SCENARIO = ("refund_ok", SUCCESSFUL, None, 0)


def scenario_for(payer: Msisdn) -> tuple[str, str | None, str | None, int]:
    return SCENARIOS.get(payer.digits[-4:], DEFAULT_SCENARIO)


class SimulatorProvider:
    def __init__(self, name: str) -> None:
        self.name = name

    # -------------------------------
    # Provider interface
    # -------------------------------
    async def request_to_pay(
        self,
        reference_id: str,
        amount: Money,
        payer: Msisdn,
        external_id: str,
        message: str,
        callback_url: str | None,
    ) -> None:
        """Like MTN's POST /requesttopay: accepted (202) now, decided later."""
        scenario, _, _, callbacks = scenario_for(payer)
        if scenario == "unavailable":
            raise ProviderUnavailable("503 SERVICE_UNAVAILABLE (simulated)")
        if len(message) > 128:
            raise ProviderRejected("payerMessage longer than 128 characters")

        now = clock.utcnow()
        decide_after = (
            APPROVAL_WINDOW
            if scenario == "never_approved"
            else timedelta(seconds=settings.simulator_approval_seconds)
        )
        async with SessionLocal() as db:
            duplicate = await db.scalar(
                select(models.SimTransaction.id).where(
                    models.SimTransaction.reference_id == reference_id
                )
            )
            if duplicate:
                # MTN answers 409 RESOURCE_ALREADY_EXIST. The request already exists, so
                # for the caller this is the same as success.
                return
            db.add(
                models.SimTransaction(
                    provider=self.name,
                    reference_id=reference_id,
                    external_id=external_id,
                    msisdn=payer.digits,
                    amount_ngwee=amount.ngwee,
                    scenario=scenario,
                    status=PENDING,
                    callback_url=callback_url,
                    callbacks_to_send=callbacks if callback_url else 0,
                    created_at=now,
                    decide_at=now + decide_after,
                )
            )
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()  # Same reference arrived twice at once: MTN answers 409

    async def get_status(self, reference_id: str) -> ProviderStatus:
        """Like MTN's GET /requesttopay/{referenceId}."""
        return await _status_of(reference_id, "collection")

    async def refund(
        self,
        reference_id: str,
        original_reference_id: str,
        amount: Money,
        payee: Msisdn,
        external_id: str,
        message: str,
    ) -> None:
        """Like a Disbursement refund: checks the original payment, then decides later."""
        async with SessionLocal() as db:
            already_sent = await db.scalar(
                select(models.SimTransaction.id).where(
                    models.SimTransaction.reference_id == reference_id
                )
            )
            if already_sent:
                return  # We already received this exact refund request
            original = await db.scalar(
                select(models.SimTransaction).where(
                    models.SimTransaction.reference_id == original_reference_id
                )
            )
            if original is None or original.status != SUCCESSFUL:
                raise ProviderRejected("Original payment not found or not successful")
            refunded = sum(
                tx.amount_ngwee
                for tx in await db.scalars(
                    select(models.SimTransaction).where(
                        models.SimTransaction.kind == "refund",
                        models.SimTransaction.external_id == original.external_id,
                        models.SimTransaction.status != FAILED,
                    )
                )
            )
            if refunded + amount.ngwee > original.amount_ngwee:
                raise ProviderRejected("Refund is larger than the original payment")

            now = clock.utcnow()
            scenario = REFUND_SCENARIOS.get(payee.digits[-4:], DEFAULT_REFUND_SCENARIO)[0]
            db.add(
                models.SimTransaction(
                    provider=self.name,
                    kind="refund",
                    reference_id=reference_id,
                    external_id=original.external_id,  # The payment this refund belongs to
                    msisdn=payee.digits,
                    amount_ngwee=amount.ngwee,
                    scenario=scenario,
                    status=PENDING,
                    created_at=now,
                    decide_at=now + timedelta(seconds=settings.simulator_approval_seconds),
                )
            )
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()  # Same refund reference twice at once: already received

    async def get_refund_status(self, reference_id: str) -> ProviderStatus:
        return await _status_of(reference_id, "refund")

    async def statement(self, since, until) -> list[StatementLine]:
        """Everything this provider decided between `since` and `until`."""
        await settle_due_transactions()
        async with SessionLocal() as db:
            rows = await db.scalars(
                select(models.SimTransaction).where(
                    models.SimTransaction.provider == self.name,
                    models.SimTransaction.status != PENDING,
                    models.SimTransaction.decide_at >= since,
                    models.SimTransaction.decide_at < until,
                )
            )
            return [
                StatementLine(
                    reference_id=tx.reference_id,
                    kind=tx.kind,
                    amount_ngwee=tx.amount_ngwee,
                    status=tx.status,
                    financial_transaction_id=tx.financial_transaction_id,
                    completed_at=tx.decide_at,
                )
                for tx in rows
            ]


async def _status_of(reference_id: str, kind: str) -> ProviderStatus:
    await settle_due_transactions()
    async with SessionLocal() as db:
        tx = await db.scalar(
            select(models.SimTransaction).where(
                models.SimTransaction.reference_id == reference_id,
                models.SimTransaction.kind == kind,
            )
        )
    if tx is None:
        raise ProviderRejected("404 RESOURCE_NOT_FOUND")
    return ProviderStatus(tx.status, tx.reason, tx.financial_transaction_id)


# -------------------------------
# Time passing on the provider's side
# -------------------------------
async def settle_due_transactions() -> int:
    """The customer has "answered" every request whose decide_at has passed."""
    now = clock.utcnow()
    async with SessionLocal() as db:
        due = list(
            await db.scalars(
                select(models.SimTransaction).where(
                    models.SimTransaction.status == PENDING,
                    models.SimTransaction.decide_at <= now,
                )
            )
        )
        for tx in due:
            table, default = (
                (REFUND_SCENARIOS, DEFAULT_REFUND_SCENARIO)
                if tx.kind == "refund"
                else (SCENARIOS, DEFAULT_SCENARIO)
            )
            _, final_status, reason, _ = table.get(tx.msisdn[-4:], default)
            tx.status = final_status
            tx.reason = reason
            if final_status == SUCCESSFUL:
                tx.financial_transaction_id = str(secrets.randbelow(10**10)).zfill(10)
        await db.commit()
        return len(due)


def callback_body(tx: models.SimTransaction) -> dict:
    """Same shape MTN sends: no referenceId, amount as a string, no signature."""
    return {
        "externalId": tx.external_id,
        "amount": f"{Money(tx.amount_ngwee).to_kwacha():f}",
        "currency": "ZMW",
        "payer": {"partyIdType": "MSISDN", "partyId": tx.msisdn},
        "status": tx.status,
        "reason": tx.reason,
        "financialTransactionId": tx.financial_transaction_id,
    }


async def send_due_callbacks(post: Callable[[str, dict], Awaitable[None]]) -> int:
    """Sends callbacks for decided requests. `post(url, body)` does the HTTP call."""
    await settle_due_transactions()
    sent = 0
    async with SessionLocal() as db:
        ready = list(
            await db.scalars(
                select(models.SimTransaction).where(
                    models.SimTransaction.status != PENDING,
                    models.SimTransaction.callbacks_to_send > 0,
                )
            )
        )
        for tx in ready:
            while tx.callbacks_to_send > 0:
                try:
                    await post(tx.callback_url, callback_body(tx))
                except Exception:  # noqa: BLE001 (MTN sends once and doesn't retry)
                    pass
                tx.callbacks_to_send -= 1
                sent += 1
        await db.commit()
    return sent
