from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import clock, models, schemas, webhooks
from app.auth import current_merchant
from app.database import get_db_session

router = APIRouter(prefix="/v1", tags=["webhooks"])


# -------------------------------
# Webhook endpoint (where we send events)
# -------------------------------
@router.put("/webhook-endpoint", response_model=schemas.WebhookEndpointCreated)
async def set_webhook_endpoint(
    payload: schemas.WebhookEndpointIn,
    merchant: models.Merchant = Depends(current_merchant),
    db: AsyncSession = Depends(get_db_session),
):
    """Sets the URL we send events to. Returns a NEW signing secret (shown once)."""
    try:
        webhooks.check_webhook_url(payload.url)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None
    merchant.webhook_url = payload.url
    merchant.webhook_secret = webhooks.new_secret()
    await db.commit()
    return {"url": merchant.webhook_url, "secret": merchant.webhook_secret}


@router.get("/webhook-endpoint", response_model=schemas.WebhookEndpointOut)
async def get_webhook_endpoint(merchant: models.Merchant = Depends(current_merchant)):
    secret = merchant.webhook_secret
    return {"url": merchant.webhook_url, "secret_hint": secret[:10] + "..." if secret else None}


# -------------------------------
# Delivery log
# -------------------------------
@router.get("/webhook-events", response_model=list[schemas.WebhookEventOut])
async def list_webhook_events(
    status_filter: str | None = Query(None, alias="status"),
    limit: int = Query(20, ge=1, le=100),
    merchant: models.Merchant = Depends(current_merchant),
    db: AsyncSession = Depends(get_db_session),
):
    """Newest first. Filter with ?status=failed to see what needs attention."""
    query = select(models.OutboxEvent).where(models.OutboxEvent.merchant_id == merchant.id)
    if status_filter:
        query = query.where(models.OutboxEvent.status == status_filter)
    events = await db.scalars(query.order_by(models.OutboxEvent.id.desc()).limit(limit))
    return [schemas.WebhookEventOut.from_event(e) for e in events]


@router.post("/webhook-events/{event_id}/resend", response_model=schemas.WebhookEventOut)
async def resend_webhook_event(
    event_id: str,
    merchant: models.Merchant = Depends(current_merchant),
    db: AsyncSession = Depends(get_db_session),
):
    """Queues an event again (e.g. after fixing a broken endpoint)."""
    event = await db.scalar(
        select(models.OutboxEvent).where(
            models.OutboxEvent.public_id == event_id,
            models.OutboxEvent.merchant_id == merchant.id,
        )
    )
    if event is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Event not found")
    event.status = "pending"
    event.attempts = 0
    event.next_attempt_at = clock.utcnow()
    await db.commit()
    return schemas.WebhookEventOut.from_event(event)
