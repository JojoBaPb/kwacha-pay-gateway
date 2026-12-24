"""
Idempotency keys: sending the same request twice must never charge a customer twice.

The merchant sends a unique "Idempotency-Key" header with every POST.
- Same key + same request again  -> we replay the first response (nothing new happens)
- Same key + different request   -> 422 (that's a bug in the merchant's code)
- Same key while the first is still running -> 409 (try again in a moment)

Based on Stripe's behaviour and the IETF "Idempotency-Key" header draft.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta

from fastapi import HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import clock, models
from app.clock import as_utc
from app.database import SessionLocal

IN_PROGRESS = "in_progress"
COMPLETED = "completed"

KEEP_KEYS_FOR = timedelta(hours=24)  # After that, a key can be used again
LOCK_TIMEOUT = timedelta(seconds=60)  # An "in progress" key older than this was abandoned
MAX_KEY_LENGTH = 255


@dataclass
class Outcome:
    status_code: int
    body: dict
    replayed: bool


def fingerprint_request(method: str, path: str, payload: dict) -> str:
    """Same request -> same fingerprint (key order in the JSON doesn't matter)."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(f"{method} {path} {canonical}".encode()).hexdigest()


async def run_once(
    db: AsyncSession,
    merchant_id: int,
    key: str | None,
    request_fingerprint: str,
    operation: Callable[[], Awaitable[tuple[int, dict]]],
) -> Outcome:
    """
    Runs `operation` at most once per (merchant, key).

    `operation` must NOT commit: its changes are committed together with the saved
    response, so a crash can never leave a payment without its idempotency record.
    """
    # 1. Check the key
    if not key:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, detail="Idempotency-Key header is required"
        )
    if len(key) > MAX_KEY_LENGTH:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Idempotency-Key is too long")

    # 2. Claim the key (or find out what happened to it before).
    #    Done in its own short session: a rollback there can't disturb this request's session.
    async with SessionLocal() as claim_db:
        claimed = await _claim(claim_db, merchant_id, key, request_fingerprint)
    if isinstance(claimed, Outcome):
        return claimed
    record_id = claimed

    # 3. Run the real work
    try:
        status_code, body = await operation()
    except Exception:
        # Nothing happened, so free the key: the merchant may fix the request and retry
        await db.rollback()
        async with SessionLocal() as cleanup_db:
            await cleanup_db.execute(
                delete(models.IdempotencyKey).where(models.IdempotencyKey.id == record_id)
            )
            await cleanup_db.commit()
        raise

    # 4. Save the response together with the work (one commit)
    record = await db.get(models.IdempotencyKey, record_id)
    record.status = COMPLETED
    record.response_status = status_code
    record.response_body = json.dumps(body, default=str)
    await db.commit()
    return Outcome(status_code, body, replayed=False)


async def _claim(
    db: AsyncSession, merchant_id: int, key: str, request_fingerprint: str
) -> int | Outcome:
    """Returns the claimed key's id, or the Outcome to send back without doing anything."""
    now = clock.utcnow()

    # 1. Try to insert the key. The unique constraint makes this a lock.
    record = models.IdempotencyKey(
        merchant_id=merchant_id,
        key=key,
        request_fingerprint=request_fingerprint,
        status=IN_PROGRESS,
        locked_at=now,
        expires_at=now + KEEP_KEYS_FOR,
    )
    db.add(record)
    try:
        await db.commit()
        return record.id
    except IntegrityError:
        await db.rollback()

    # 2. The key exists: look at it
    existing = await db.scalar(
        select(models.IdempotencyKey).where(
            models.IdempotencyKey.merchant_id == merchant_id, models.IdempotencyKey.key == key
        )
    )
    if existing is None:  # It was deleted a moment ago (the first request failed)
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Please retry this request")

    if as_utc(existing.expires_at) <= now:
        # Older than 24 hours: forget it and start again
        await db.delete(existing)
        await db.commit()
        return await _claim(db, merchant_id, key, request_fingerprint)

    if existing.request_fingerprint != request_fingerprint:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="This Idempotency-Key was already used with a different request",
        )

    if existing.status == COMPLETED:
        return Outcome(existing.response_status, json.loads(existing.response_body), replayed=True)

    if as_utc(existing.locked_at) > now - LOCK_TIMEOUT:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="A request with this Idempotency-Key is still being processed",
        )

    # 3. Abandoned "in progress" key (the server crashed mid-request): take it over
    existing.locked_at = now
    await db.commit()
    return existing.id
