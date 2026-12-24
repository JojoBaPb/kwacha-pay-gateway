"""
Transactional outbox: queue a webhook in the same transaction as the change it describes.

If the transaction commits, the event is saved and the worker will deliver it.
If it rolls back, the event disappears with it. Merchants never hear about something
that didn't happen, and never miss something that did.
"""

from __future__ import annotations

import json

from app import clock, models, security


def build_payload(event_id: str, event_type: str, data: dict) -> str:
    """Standard Webhooks payload shape: {type, timestamp, data}."""
    return json.dumps(
        {
            "id": event_id,
            "type": event_type,
            "timestamp": clock.utcnow().isoformat(),
            "data": data,
        },
        separators=(",", ":"),
    )


def queue(payment: models.Payment, event_type: str, data: dict) -> None:
    """Adds a webhook for a payment. Saved when the payment's transaction commits."""
    event_id = security.new_public_id("evt")
    payment.outbox_events.add(
        models.OutboxEvent(
            public_id=event_id,
            merchant_id=payment.merchant_id,
            type=event_type,
            payload=build_payload(event_id, event_type, data),
            status="pending",
            next_attempt_at=clock.utcnow(),
        )
    )
