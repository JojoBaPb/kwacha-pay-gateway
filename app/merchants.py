"""Merchant onboarding and API key management."""

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import ledger, models, security
from app.config import settings


async def create_merchant(
    db: AsyncSession, name: str, email: str, fee_basis_points: int | None = None
) -> tuple[models.Merchant, str]:
    """Creates a merchant, its ledger account and a first API key. Returns (merchant, api_key)."""
    # 1. Create the merchant
    merchant = models.Merchant(
        public_id=security.new_public_id("mer"),
        name=name,
        email=email,
        status="active",
        fee_basis_points=(
            settings.default_fee_basis_points if fee_basis_points is None else fee_basis_points
        ),
    )
    db.add(merchant)
    await db.flush()  # Gives the merchant its id

    # 2. Open its ledger account (what we owe this merchant)
    await ledger.ensure_account(
        db, ledger.merchant_balance(merchant.id), ledger.LIABILITY, f"Balance owed to {name}"
    )

    # 3. Issue the first API key
    api_key = await issue_api_key(db, merchant)
    await db.commit()
    return merchant, api_key


async def issue_api_key(db: AsyncSession, merchant: models.Merchant) -> str:
    """Creates a new API key. The plain key only exists in this return value."""
    plain = security.new_api_key()
    db.add(
        models.ApiKey(
            public_id=security.new_public_id("key"),
            merchant_id=merchant.id,
            prefix=security.display_prefix(plain),
            key_hash=security.fingerprint(plain),
        )
    )
    await db.flush()
    return plain


async def find_by_api_key(db: AsyncSession, plain_key: str) -> models.ApiKey | None:
    """Looks a key up by its fingerprint (the plain key is never stored)."""
    return await db.scalar(
        select(models.ApiKey).where(models.ApiKey.key_hash == security.fingerprint(plain_key))
    )


async def get_merchant(db: AsyncSession, public_id: str) -> models.Merchant | None:
    return await db.scalar(select(models.Merchant).where(models.Merchant.public_id == public_id))


async def revoke_api_key(db: AsyncSession, key_public_id: str) -> bool:
    """Revokes a key. Returns False if the key doesn't exist."""
    key = await db.scalar(select(models.ApiKey).where(models.ApiKey.public_id == key_public_id))
    if key is None:
        return False
    if key.revoked_at is None:
        key.revoked_at = datetime.now(UTC)
        await db.commit()
    return True
