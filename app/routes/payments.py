from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from app import collection, idempotency, models, payments, refunds, schemas
from app.auth import current_merchant
from app.database import get_db_session
from app.money import Money
from app.phones import PhoneNumberError, parse_msisdn

router = APIRouter(prefix="/v1/payments", tags=["payments"])
refund_router = APIRouter(prefix="/v1/refunds", tags=["refunds"])


@router.post("", response_model=schemas.PaymentOut, status_code=201)
async def create_payment(
    payload: schemas.PaymentCreate,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    merchant: models.Merchant = Depends(current_merchant),
    db: AsyncSession = Depends(get_db_session),
):
    """
    Creates a payment. Requires an Idempotency-Key header (a fresh UUID per payment),
    so retrying after a network error can never charge the customer twice.
    """

    async def operation() -> tuple[int, dict]:
        # 1. Validate the phone number
        try:
            phone = parse_msisdn(payload.phone)
        except PhoneNumberError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None

        # 2. Add the payment (committed by the idempotency layer)
        try:
            payment = await payments.create_payment(
                db,
                merchant,
                Money(payload.amount),
                phone,
                payload.reference,
                payload.description,
                payload.provider,
            )
        except payments.PaymentRejected as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None
        return 201, schemas.PaymentOut.from_payment(payment).model_dump(mode="json")

    outcome = await idempotency.run_once(
        db,
        merchant.id,
        idempotency_key,
        idempotency.fingerprint_request("POST", "/v1/payments", payload.model_dump()),
        operation,
    )
    headers = {"Idempotent-Replayed": "true"} if outcome.replayed else {}

    # Send the prompt to the customer's phone right after answering the merchant.
    # If that fails (or the API restarts), the worker retries it.
    submit = BackgroundTask(collection.submit_payment, outcome.body["id"])
    return JSONResponse(
        outcome.body, status_code=outcome.status_code, headers=headers, background=submit
    )


@router.get("/{payment_id}", response_model=schemas.PaymentOut)
async def get_payment(
    payment_id: str,
    merchant: models.Merchant = Depends(current_merchant),
    db: AsyncSession = Depends(get_db_session),
):
    """404 for other merchants' payments too (we don't even confirm they exist)."""
    payment = await payments.get_payment(db, merchant, payment_id)
    if payment is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Payment not found")
    return schemas.PaymentOut.from_payment(payment)


@router.get("", response_model=list[schemas.PaymentOut])
async def list_payments(
    status_filter: str | None = Query(None, alias="status"),
    limit: int = Query(20, ge=1, le=100),
    merchant: models.Merchant = Depends(current_merchant),
    db: AsyncSession = Depends(get_db_session),
):
    """The merchant's payments, newest first."""
    found = await payments.list_payments(db, merchant, status_filter, limit)
    return [schemas.PaymentOut.from_payment(p) for p in found]


# -------------------------------
# Refunds
# -------------------------------
@router.post("/{payment_id}/refunds", response_model=schemas.RefundOut, status_code=201)
async def create_refund(
    payment_id: str,
    payload: schemas.RefundCreate,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    merchant: models.Merchant = Depends(current_merchant),
    db: AsyncSession = Depends(get_db_session),
):
    """Refunds all or part of a succeeded payment. Requires an Idempotency-Key."""

    async def operation() -> tuple[int, dict]:
        payment = await payments.get_payment(db, merchant, payment_id)
        if payment is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Payment not found")
        amount = Money(payload.amount) if payload.amount is not None else None
        try:
            refund = await refunds.create_refund(db, merchant, payment, amount, payload.reason)
        except refunds.RefundRejected as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None
        except refunds.RefundConflict as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, detail=f"{exc}. Please retry.") from None
        return 201, schemas.RefundOut.from_refund(refund).model_dump(mode="json")

    outcome = await idempotency.run_once(
        db,
        merchant.id,
        idempotency_key,
        idempotency.fingerprint_request(
            "POST", f"/v1/payments/{payment_id}/refunds", payload.model_dump()
        ),
        operation,
    )
    headers = {"Idempotent-Replayed": "true"} if outcome.replayed else {}
    submit = BackgroundTask(refunds.submit_refund, outcome.body["id"])
    return JSONResponse(
        outcome.body, status_code=outcome.status_code, headers=headers, background=submit
    )


@refund_router.get("/{refund_id}", response_model=schemas.RefundOut)
async def get_refund(
    refund_id: str,
    merchant: models.Merchant = Depends(current_merchant),
    db: AsyncSession = Depends(get_db_session),
):
    refund = await db.scalar(
        select(models.Refund).where(
            models.Refund.public_id == refund_id, models.Refund.merchant_id == merchant.id
        )
    )
    if refund is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Refund not found")
    return schemas.RefundOut.from_refund(refund)
