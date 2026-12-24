from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app import ledger, models, schemas
from app.auth import current_merchant
from app.database import get_db_session
from app.routes.admin import merchant_out

router = APIRouter(prefix="/v1", tags=["merchant"])


@router.get("/me", response_model=schemas.MerchantOut)
async def who_am_i(merchant: models.Merchant = Depends(current_merchant)):
    """The merchant that owns the API key used for this request."""
    return merchant_out(merchant)


@router.get("/balance", response_model=schemas.Balance)
async def get_balance(
    merchant: models.Merchant = Depends(current_merchant),
    db: AsyncSession = Depends(get_db_session),
):
    """What the gateway owes this merchant right now (read straight from the ledger)."""
    amount = await ledger.balance(db, ledger.merchant_balance(merchant.id))
    return {"ngwee": amount.ngwee, "display": amount.format()}
