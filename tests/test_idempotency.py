import asyncio
from datetime import timedelta

from sqlalchemy import func, select, update

from app import clock, idempotency, models
from app.database import SessionLocal

PAYMENT = {
    "amount": 15_000,
    "phone": "0961234567",
    "reference": "ORDER-1001",
    "description": "Cement x3",
}


async def post(client, auth, key, body=PAYMENT):
    headers = {**auth}
    if key is not None:
        headers["Idempotency-Key"] = key
    return await client.post("/v1/payments", json=body, headers=headers)


async def count_payments() -> int:
    async with SessionLocal() as db:
        return await db.scalar(select(func.count()).select_from(models.Payment))


# -------------------------------
# The basic promise
# -------------------------------


async def test_the_key_is_required(client, auth):
    assert (await post(client, auth, key=None)).status_code == 400


async def test_a_retry_replays_the_first_answer_and_charges_once(client, auth):
    first = await post(client, auth, "order-1001-attempt")
    retry = await post(client, auth, "order-1001-attempt")

    assert first.status_code == retry.status_code == 201
    assert retry.json() == first.json()
    assert retry.headers["idempotent-replayed"] == "true"
    assert "idempotent-replayed" not in first.headers
    assert await count_payments() == 1


async def test_same_key_with_a_different_request_is_a_bug(client, auth):
    await post(client, auth, "k1")
    changed = await post(client, auth, "k1", {**PAYMENT, "amount": 99_999})

    assert changed.status_code == 422
    assert await count_payments() == 1


async def test_keys_belong_to_one_merchant(client, auth):
    other = (
        await client.post(
            "/v1/admin/merchants",
            json={"name": "Mwila Foods", "email": "mwila@example.com"},
            headers={"Authorization": "Bearer dev-admin-token"},
        )
    ).json()
    other_auth = {"Authorization": f"Bearer {other['api_key']}"}

    await post(client, auth, "shared-key")
    theirs = await post(client, other_auth, "shared-key")

    assert theirs.status_code == 201
    assert "idempotent-replayed" not in theirs.headers
    assert await count_payments() == 2


async def test_a_failed_request_frees_the_key(client, auth):
    bad = await post(client, auth, "k2", {**PAYMENT, "phone": "0211234567"})  # landline
    fixed = await post(client, auth, "k2")

    assert bad.status_code == 422
    assert fixed.status_code == 201


# -------------------------------
# Concurrency and recovery
# -------------------------------


async def test_ten_simultaneous_retries_create_exactly_one_payment(client, auth):
    responses = await asyncio.gather(*(post(client, auth, "double-click") for _ in range(10)))

    codes = sorted(r.status_code for r in responses)
    assert await count_payments() == 1
    assert set(codes) <= {201, 409}  # 201 = done (or replayed), 409 = "still in progress"
    assert 201 in codes


async def test_an_abandoned_key_is_taken_over_after_the_lock_timeout(client, auth, merchant):
    # Pretend a server crashed while handling this key 2 minutes ago
    async with SessionLocal() as db:
        merchant_row = await db.scalar(
            select(models.Merchant).where(models.Merchant.public_id == merchant["id"])
        )
        now = clock.utcnow()
        db.add(
            models.IdempotencyKey(
                merchant_id=merchant_row.id,
                key="crashed",
                request_fingerprint=idempotency.fingerprint_request(
                    "POST", "/v1/payments", {**PAYMENT, "provider": None}
                ),
                status=idempotency.IN_PROGRESS,
                locked_at=now - timedelta(minutes=2),
                expires_at=now + timedelta(hours=23),
            )
        )
        await db.commit()

    response = await post(client, auth, "crashed")

    assert response.status_code == 201
    assert await count_payments() == 1


async def test_a_fresh_in_progress_key_answers_409(client, auth, merchant):
    await post(client, auth, "busy")
    async with SessionLocal() as db:
        await db.execute(
            update(models.IdempotencyKey).values(
                status=idempotency.IN_PROGRESS, locked_at=clock.utcnow()
            )
        )
        await db.commit()

    assert (await post(client, auth, "busy")).status_code == 409


async def test_keys_expire_after_24_hours(client, auth):
    await post(client, auth, "yesterday")
    async with SessionLocal() as db:
        await db.execute(
            update(models.IdempotencyKey).values(expires_at=clock.utcnow() - timedelta(seconds=1))
        )
        await db.commit()

    again = await post(client, auth, "yesterday")

    assert again.status_code == 201
    assert "idempotent-replayed" not in again.headers
    assert await count_payments() == 2


def test_fingerprints_ignore_key_order():
    a = idempotency.fingerprint_request("POST", "/x", {"a": 1, "b": 2})
    b = idempotency.fingerprint_request("POST", "/x", {"b": 2, "a": 1})
    assert a == b
