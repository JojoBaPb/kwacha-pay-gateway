from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, payments, schemas
from app.auth import current_merchant
from app.database import get_db_session
from app.money import Money
from app.phones import PhoneNumberError, parse_msisdn

router = APIRouter(prefix="/v1/payments", tags=["payments"])


@router.post("", response_model=schemas.PaymentOut, status_code=201)
async def create_payment(
    payload: schemas.PaymentCreate,
    merchant: models.Merchant = Depends(current_merchant),
    db: AsyncSession = Depends(get_db_session),
):
    """Creates a payment. The response already shows the fee (fee disclosure)."""
    # 1. Validate the phone number
    try:
        phone = parse_msisdn(payload.phone)
    except PhoneNumberError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None

    # 2. Save it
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
    return schemas.PaymentOut.from_payment(payment)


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
