"""
Signing and delivering webhooks (Standard Webhooks spec, standardwebhooks.com).

Every webhook carries three headers:
    webhook-id         evt_...   (the merchant uses it to ignore duplicates)
    webhook-timestamp  1731500000 (seconds; old messages are rejected -> no replays)
    webhook-signature  v1,<base64 HMAC-SHA256 of "id.timestamp.body">

Delivery is at-least-once: retried with growing gaps until the merchant answers 2xx,
then given up ("failed") after about 2 days. Merchants can ask for a resend.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import logging
import random
import secrets
from collections.abc import Awaitable, Callable
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import select

from app import clock, models
from app.config import settings
from app.database import SessionLocal

log = logging.getLogger(__name__)

SECRET_PREFIX = "whsec_"
TOLERANCE = timedelta(minutes=5)  # Older (or newer) timestamps are refused
LEASE = timedelta(seconds=60)  # How long a worker "owns" an event while sending it

# Wait before attempt 2, 3, 4... (about 2 days in total, then give up)
RETRY_SCHEDULE = [
    timedelta(seconds=5),
    timedelta(seconds=30),
    timedelta(minutes=2),
    timedelta(minutes=10),
    timedelta(minutes=30),
    timedelta(hours=1),
    timedelta(hours=3),
    timedelta(hours=6),
    timedelta(hours=12),
    timedelta(hours=24),
]
MAX_ATTEMPTS = len(RETRY_SCHEDULE) + 1


# -------------------------------
# Secrets and signatures
# -------------------------------
def new_secret() -> str:
    return SECRET_PREFIX + base64.b64encode(secrets.token_bytes(24)).decode()


def _key(secret: str) -> bytes:
    return base64.b64decode(secret.removeprefix(SECRET_PREFIX))


def sign(secret: str, event_id: str, timestamp: int, body: str) -> str:
    signed = f"{event_id}.{timestamp}.{body}".encode()
    digest = hmac.new(_key(secret), signed, hashlib.sha256).digest()
    return "v1," + base64.b64encode(digest).decode()


def verify(secret: str, headers: dict, body: str, now: int | None = None) -> bool:
    """
    What a MERCHANT runs to check a webhook really came from us.
    Shipped here so merchants (and our tests) use exactly the same rules.
    """
    try:
        event_id = headers["webhook-id"]
        timestamp = int(headers["webhook-timestamp"])
        signatures = headers["webhook-signature"].split()
    except (KeyError, ValueError):
        return False
    now = int(clock.utcnow().timestamp()) if now is None else now
    if abs(now - timestamp) > TOLERANCE.total_seconds():
        return False  # Too old or from the future: maybe a replayed message
    expected = sign(secret, event_id, timestamp, body)
    return any(hmac.compare_digest(expected, given) for given in signatures)


# -------------------------------
# Webhook URL safety (SSRF)
# -------------------------------
def check_webhook_url(url: str) -> None:
    """
    Merchants choose where we send webhooks. Without checks, someone could make our
    server call internal machines (databases, cloud metadata at 169.254.169.254...).
    This is called SSRF: Server-Side Request Forgery.
    """
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host:
        raise ValueError("Webhook URL must be an http(s) URL")
    if settings.environment != "production":
        return  # Local development may use http://localhost
    if parts.scheme != "https":
        raise ValueError("Webhook URL must use https")
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".internal"):
        raise ValueError("Webhook URL can't point at internal hosts")
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
        raise ValueError("Webhook URL can't point at private or internal addresses")


# -------------------------------
# Delivery
# -------------------------------
Post = Callable[[str, dict, str], Awaitable[int]]  # (url, headers, body) -> HTTP status


def next_delay(attempts: int) -> timedelta:
    """Wait after `attempts` failed tries, with +/-10% jitter so retries don't arrive in waves."""
    base = RETRY_SCHEDULE[min(attempts, len(RETRY_SCHEDULE)) - 1]
    return base * random.uniform(0.9, 1.1)


async def _claim_due_events(limit: int = 50) -> list[int]:
    """
    Takes a "lease" on due events: pushes next_attempt_at forward so no other worker
    picks them up while we're sending. If we crash, the lease runs out and they're retried.
    """
    now = clock.utcnow()
    async with SessionLocal() as db:
        due = list(
            await db.scalars(
                select(models.OutboxEvent)
                .where(
                    models.OutboxEvent.status == "pending",
                    models.OutboxEvent.next_attempt_at <= now,
                )
                .order_by(models.OutboxEvent.id)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        )
        for event in due:
            event.next_attempt_at = now + LEASE
        await db.commit()
        return [event.id for event in due]


async def deliver_due(post: Post) -> dict:
    """Sends every due webhook once. Returns counters."""
    done = {"delivered": 0, "retrying": 0, "failed": 0, "no_endpoint": 0}

    for event_id in await _claim_due_events():
        async with SessionLocal() as db:
            event = await db.get(models.OutboxEvent, event_id)
            merchant = await db.get(models.Merchant, event.merchant_id)

            # 1. Nowhere to send it
            if not merchant.webhook_url or not merchant.webhook_secret:
                event.status = "no_endpoint"
                done["no_endpoint"] += 1
                await db.commit()
                continue

            # 2. Sign and send
            timestamp = int(clock.utcnow().timestamp())
            headers = {
                "content-type": "application/json",
                "webhook-id": event.public_id,
                "webhook-timestamp": str(timestamp),
                "webhook-signature": sign(
                    merchant.webhook_secret, event.public_id, timestamp, event.payload
                ),
            }
            event.attempts += 1
            try:
                status_code = await post(merchant.webhook_url, headers, event.payload)
                error = None if 200 <= status_code < 300 else f"HTTP {status_code}"
            except Exception as exc:  # noqa: BLE001 (timeouts, refused connections...)
                error = type(exc).__name__

            # 3. Record what happened
            if error is None:
                event.status = "delivered"
                event.delivered_at = clock.utcnow()
                event.last_error = None
                done["delivered"] += 1
            elif event.attempts >= MAX_ATTEMPTS:
                event.status = "failed"  # Dead letter: a human (or a resend) must look at it
                event.last_error = error
                done["failed"] += 1
            else:
                event.next_attempt_at = clock.utcnow() + next_delay(event.attempts)
                event.last_error = error
                done["retrying"] += 1
            await db.commit()

    return done
