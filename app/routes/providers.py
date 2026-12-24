import logging

from fastapi import APIRouter, HTTPException, Request, status

from app import collection, payments

log = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/providers", tags=["provider callbacks"])


@router.api_route("/{provider}/callbacks/{payment_id}", methods=["POST", "PUT"])
async def provider_callback(provider: str, payment_id: str, request: Request):
    """
    Called by the provider when a payment is decided (MTN uses PUT or POST).

    MTN callbacks are NOT signed, so anyone could send one. We never trust the body:
    a callback only tells us "go and check", and refresh_payment() asks the provider
    for the real status.
    """
    body = await request.body()
    log.info("Callback from %s for %s (%d bytes)", provider, payment_id, len(body))

    new_status = await collection.refresh_payment(payment_id, provider)
    if new_status is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Unknown payment")
    return {"received": True, "final": new_status in payments.FINAL_STATES}
