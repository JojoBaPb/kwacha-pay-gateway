from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit, clock, compliance, crypto, merchants, models, reconciliation, schemas
from app.auth import require_admin
from app.config import settings
from app.database import get_db_session
from app.phones import PhoneNumberError, parse_msisdn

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
    audit.record(db, "admin", "merchant.created", merchant.public_id, name=payload.name)
    await db.commit()
    await db.refresh(merchant)
    return {**merchant_out(merchant), "api_key": api_key}


@router.post("/merchants/{merchant_id}/suspend", response_model=schemas.MerchantOut)
async def suspend_merchant(merchant_id: str, db: AsyncSession = Depends(get_db_session)):
    """Blocks a merchant from using the API (e.g. during a fraud investigation)."""
    merchant = await merchants.get_merchant(db, merchant_id)
    if merchant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Merchant not found")
    merchant.status = "suspended"
    audit.record(db, "admin", "merchant.suspended", merchant.public_id)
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
    audit.record(db, "admin", "api_key.issued", merchant.public_id)
    await db.commit()
    key = await merchants.find_by_api_key(db, api_key)
    return {"id": key.public_id, "api_key": api_key}


@router.delete("/api-keys/{key_id}", status_code=204)
async def revoke_api_key(key_id: str, db: AsyncSession = Depends(get_db_session)):
    """Revokes a key immediately (e.g. after it leaked)."""
    if not await merchants.revoke_api_key(db, key_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="API key not found")
    audit.record(db, "admin", "api_key.revoked", key_id)
    await db.commit()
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
    audit.record(db, "admin", "reconciliation_break.resolved", str(item.id), note=payload.note)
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


# -------------------------------
# Compliance
# -------------------------------
@router.put("/merchants/{merchant_id}/kyc-tier", response_model=schemas.MerchantOut)
async def set_kyc_tier(
    merchant_id: str, payload: schemas.KycTierIn, db: AsyncSession = Depends(get_db_session)
):
    """Raises or lowers a merchant's daily limit after (re)checking their KYC documents."""
    merchant = await merchants.get_merchant(db, merchant_id)
    if merchant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Merchant not found")
    old_tier = merchant.kyc_tier
    merchant.kyc_tier = payload.tier
    audit.record(db, "admin", "merchant.kyc_tier", merchant_id, old=old_tier, new=payload.tier)
    await db.commit()
    return merchant_out(merchant)


@router.get("/compliance/flags", response_model=list[schemas.FlagOut])
async def list_flags(
    status_filter: str | None = Query("open", alias="status"),
    db: AsyncSession = Depends(get_db_session),
):
    """Open flags first need a decision: report to the FIC or close with a reason."""
    query = select(models.ComplianceFlag).order_by(models.ComplianceFlag.review_by)
    if status_filter:
        query = query.where(models.ComplianceFlag.status == status_filter)
    return [schemas.FlagOut.from_flag(f) for f in await db.scalars(query)]


@router.post("/compliance/flags/{flag_id}/close", response_model=schemas.FlagOut)
async def close_flag(
    flag_id: int, payload: schemas.CloseFlag, db: AsyncSession = Depends(get_db_session)
):
    flag = await db.get(models.ComplianceFlag, flag_id)
    if flag is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Flag not found")
    flag.status = "closed"
    flag.review_note = payload.note
    audit.record(db, "admin", "compliance_flag.closed", str(flag_id), note=payload.note)
    await db.commit()
    return schemas.FlagOut.from_flag(flag)


# -------------------------------
# Data subject requests (Data Protection Act 2021)
# -------------------------------
def _phone_hash(phone: str) -> str:
    try:
        return crypto.fingerprint(parse_msisdn(phone).digits)
    except PhoneNumberError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None


@router.post("/data-subjects/access")
async def data_subject_access(
    payload: schemas.DataSubjectRequest, db: AsyncSession = Depends(get_db_session)
):
    """Right of access: every payment we hold for this phone number."""
    payer_hash = _phone_hash(payload.phone)
    found = await db.scalars(select(models.Payment).where(models.Payment.payer_hash == payer_hash))
    audit.record(db, "admin", "data_subject.access", "phone:" + payer_hash[:12])
    await db.commit()
    return {
        "payments": [
            {
                "id": p.public_id,
                "amount": p.amount_ngwee,
                "status": p.status,
                "description": p.description,
                "created_at": p.created_at,
            }
            for p in found
        ]
    }


@router.post("/data-subjects/erase")
async def data_subject_erase(
    payload: schemas.DataSubjectRequest, db: AsyncSession = Depends(get_db_session)
):
    """
    Right to erasure, within the law: payment records must be kept for the AML retention
    period (a legal obligation), so only records older than that are pseudonymised now.
    """
    payer_hash = _phone_hash(payload.phone)
    erased = await compliance.erase_personal_data(db, payer_hash)
    kept = await db.scalar(
        select(func.count())
        .select_from(models.Payment)
        .where(models.Payment.payer_hash == payer_hash)
    )
    audit.record(db, "admin", "data_subject.erase", "phone:" + payer_hash[:12], erased=erased)
    await db.commit()
    return {
        "erased_now": erased,
        "kept_for_legal_obligation": kept,
        "reason": (
            "Payment records are kept for "
            f"{settings.record_retention_years} years under the FIC Act and BoZ E-Money "
            "Directives, then the phone number is erased automatically."
        ),
    }


@router.get("/audit-log")
async def get_audit_log(
    limit: int = Query(50, ge=1, le=500), db: AsyncSession = Depends(get_db_session)
):
    rows = await db.scalars(
        select(models.AuditLog).order_by(models.AuditLog.id.desc()).limit(limit)
    )
    return [
        {"actor": r.actor, "action": r.action, "target": r.target, "created_at": r.created_at}
        for r in rows
    ]
