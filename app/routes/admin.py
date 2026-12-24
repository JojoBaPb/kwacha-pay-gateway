from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app import merchants, schemas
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
