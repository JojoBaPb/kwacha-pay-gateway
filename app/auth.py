"""FastAPI dependencies that decide who is calling."""

from fastapi import Depends, HTTPException, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app import merchants, models, security
from app.config import settings
from app.database import get_db_session

bearer = HTTPBearer(auto_error=False)


async def require_admin(
    credentials: HTTPAuthorizationCredentials | None = Security(bearer),
) -> None:
    """Only the operator of the gateway (us) may onboard merchants."""
    if credentials is None or not security.tokens_match(
        credentials.credentials, settings.admin_token
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Admin token required")


async def current_merchant(
    credentials: HTTPAuthorizationCredentials | None = Security(bearer),
    db: AsyncSession = Depends(get_db_session),
) -> models.Merchant:
    """
    The merchant behind the API key in "Authorization: Bearer kp_test_...".
    401 = we don't know you, 403 = we know you but you're not allowed right now.
    """
    if credentials is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="API key required")

    key = await merchants.find_by_api_key(db, credentials.credentials)
    if key is None or key.revoked_at is not None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Invalid or revoked API key")

    merchant = await db.get(models.Merchant, key.merchant_id)
    if merchant.status != "active":
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Merchant account is not active")
    return merchant
