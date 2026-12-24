from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app import clock, merchants, models, reconciliation, schemas
from app.auth import require_admin
from app.database import get_db_session

router = APIRouter(prefix="/v1/admin", tags=["admin"], dependencies=[Depends(require_admin)])


def merchant_out(merchant) -> dict:
    return {
        "id": merchant.public_id,
        "name": merchant.name,
        "email": merchant.email,
        "status": merchant.status,
        "fee_basis_points": merchant.fee_basis_points,
        "created_at": merchant.created_at,
    }


# -------------------------------
# Merchant onboarding
# -------------------------------
@router.post("/merchants", response_model=schemas.MerchantCreated, status_code=201)
async def create_merchant(
    payload: schemas.MerchantCreate, db: AsyncSession = Depends(get_db_session)
):
    """Onboards a merchant and returns its first API key (shown once)."""
    merchant, api_key = await merchants.create_merchant(
        db, payload.name, str(payload.email), payload.fee_basis_points
    )
    await db.refresh(merchant)
    return {**merchant_out(merchant), "api_key": api_key}


@router.post("/merchants/{merchant_id}/suspend", response_model=schemas.MerchantOut)
async def suspend_merchant(merchant_id: str, db: AsyncSession = Depends(get_db_session)):
    """Blocks a merchant from using the API (e.g. during a fraud investigation)."""
    merchant = await merchants.get_merchant(db, merchant_id)
    if merchant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Merchant not found")
    merchant.status = "suspended"
    await db.commit()
    return merchant_out(merchant)


# -------------------------------
# API keys
# -------------------------------
@router.post(
    "/merchants/{merchant_id}/api-keys", response_model=schemas.ApiKeyCreated, status_code=201
)
async def create_api_key(merchant_id: str, db: AsyncSession = Depends(get_db_session)):
    """Issues an extra key (e.g. to rotate keys without downtime)."""
    merchant = await merchants.get_merchant(db, merchant_id)
    if merchant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Merchant not found")
    api_key = await merchants.issue_api_key(db, merchant)
    await db.commit()
    key = await merchants.find_by_api_key(db, api_key)
    return {"id": key.public_id, "api_key": api_key}


@router.delete("/api-keys/{key_id}", status_code=204)
async def revoke_api_key(key_id: str, db: AsyncSession = Depends(get_db_session)):
    """Revokes a key immediately (e.g. after it leaked)."""
    if not await merchants.revoke_api_key(db, key_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="API key not found")
    return Response(status_code=204)


# -------------------------------
# Reconciliation and safeguarding
# -------------------------------
@router.post("/reconciliation", response_model=schemas.ReconciliationOut, status_code=201)
async def run_reconciliation(provider: str = Query("mtn"), day: date | None = Query(None)):
    """Compares one day of a provider's statement with our records (default: today)."""
    run = await reconciliation.reconcile(provider, day or clock.utcnow().date())
    return schemas.ReconciliationOut.from_run(run)


@router.post("/reconciliation/breaks/{break_id}/resolve", response_model=schemas.BreakOut)
async def resolve_break(
    break_id: int, payload: schemas.ResolveBreak, db: AsyncSession = Depends(get_db_session)
):
    """Marks a break as investigated, with a note explaining what was done."""
    item = await db.get(models.ReconciliationBreak, break_id)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Break not found")
    item.resolved = True
    item.resolution_note = payload.note
    await db.commit()
    return schemas.BreakOut.from_break(item)


@router.get("/safeguarding")
async def get_safeguarding(db: AsyncSession = Depends(get_db_session)):
    """Is customer money fully covered? (BoZ E-Money Directives 19-21)"""
    return await reconciliation.safeguarding(db)


@router.get("/settlements")
async def get_settlements(
    as_of: date | None = Query(None), db: AsyncSession = Depends(get_db_session)
):
    """What must be paid out to merchants, and by when (2 business days)."""
    return await reconciliation.settlement_report(db, as_of or clock.utcnow().date())
