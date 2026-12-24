"""Metrics, and what happens when a worker dies in the middle of a payment."""

import uuid
from urllib.parse import urlsplit

import pytest
from sqlalchemy import func, select

from app import collection, ledger, models
from app.config import Settings
from app.database import SessionLocal
from app.providers import simulator as sim

METRICS = {"Authorization": "Bearer dev-metrics-token"}


async def pay(client, auth, phone="0961234567", amount=10_000):
    body = {"amount": amount, "phone": phone, "reference": "ORDER-1", "description": "Cement"}
    headers = {**auth, "Idempotency-Key": str(uuid.uuid4())}
    response = await client.post("/v1/payments", json=body, headers=headers)
    assert response.status_code == 201
    return response.json()


async def approve_all(client, time_machine):
    async def courier(url, payload):
        await client.post(urlsplit(url).path, json=payload)

    time_machine(5)
    await sim.send_due_callbacks(courier)


def metric(text: str, name: str) -> float:
    """One value from the Prometheus text format, e.g. 'kwacha_payments{status="failed"}'."""
    for line in text.splitlines():
        if line.startswith(name + " "):
            return float(line.split()[-1])
    raise AssertionError(f"{name} not found")


async def counts() -> tuple[int, int]:
    """(journal entries, simulator transactions)"""
    async with SessionLocal() as db:
        entries = await db.scalar(select(func.count()).select_from(models.JournalEntry))
        sent = await db.scalar(select(func.count()).select_from(models.SimTransaction))
    return entries, sent


class WorkerKilled(Exception):
    """Stands in for `kill -9`: the process stops at the worst possible moment."""


# -------------------------------
# Metrics
# -------------------------------


async def test_metrics_need_the_metrics_token(client):
    assert (await client.get("/metrics")).status_code == 401
    assert (await client.get("/metrics", headers=METRICS)).status_code == 200


async def test_metrics_show_the_payment_funnel(client, auth, time_machine):
    await pay(client, auth)
    await pay(client, auth, phone="0961230002")  # NOT_ENOUGH_FUNDS
    await approve_all(client, time_machine)
    await pay(client, auth, phone="0971234567")  # still waiting

    text = (await client.get("/metrics", headers=METRICS)).text

    assert metric(text, 'kwacha_payments{status="succeeded"}') == 1
    assert metric(text, 'kwacha_payments{status="failed"}') == 1
    assert metric(text, 'kwacha_payments{status="pending"}') == 1
    assert metric(text, 'kwacha_payments{status="expired"}') == 0  # zeros are there too
    assert metric(text, "kwacha_oldest_pending_payment_seconds") >= 0


async def test_metrics_use_the_route_template_not_the_real_id(client, auth):
    payment = await pay(client, auth)
    await client.get(f"/v1/payments/{payment['id']}", headers=auth)

    text = (await client.get("/metrics", headers=METRICS)).text

    assert 'route="/v1/payments/{payment_id}"' in text
    assert payment["id"] not in text  # one time series per route, not one per payment


def test_production_refuses_the_development_metrics_token():
    unsafe = Settings(
        environment="production",
        database_url="postgresql+asyncpg://x/y",
        admin_token="real",
        secret_pepper="real",
    )
    with pytest.raises(RuntimeError, match="METRICS_TOKEN"):
        unsafe.check_safe()


# -------------------------------
# Chaos: kill the worker mid-payment
# -------------------------------


async def test_worker_killed_after_the_provider_accepted_the_prompt(
    client, auth, merchant, time_machine, monkeypatch
):
    # 1. Create a payment, but don't let the API submit it (the worker will)
    real_submit = collection.submit_payment

    async def not_now(public_id):
        return None

    monkeypatch.setattr(collection, "submit_payment", not_now)
    payment = await pay(client, auth)
    monkeypatch.setattr(collection, "submit_payment", real_submit)

    # 2. The worker sends the prompt... and dies before saving "pending"
    async def killed(db, public_id):
        raise WorkerKilled

    real_commit = collection.commit_unless_stale
    monkeypatch.setattr(collection, "commit_unless_stale", killed)
    with pytest.raises(WorkerKilled):
        await collection.submit_payment(payment["id"])
    monkeypatch.setattr(collection, "commit_unless_stale", real_commit)  # a fresh worker

    # 3. Nothing was saved on our side, but the customer's phone already got the prompt
    shown = (await client.get(f"/v1/payments/{payment['id']}", headers=auth)).json()
    assert shown["status"] == "created"
    assert await counts() == (0, 1)

    # 4. A new worker retries with the SAME reference: the provider knows it already
    await collection.submit_payment(payment["id"])
    assert await counts() == (0, 1)  # still ONE prompt: the customer isn't asked twice

    # 5. The customer approves, money is booked once, the ledger still balances
    await approve_all(client, time_machine)
    shown = (await client.get(f"/v1/payments/{payment['id']}", headers=auth)).json()
    assert shown["status"] == "succeeded"
    assert await counts() == (1, 1)
    async with SessionLocal() as db:
        assert await ledger.trial_balance(db) == 0


async def test_worker_killed_while_booking_the_money(
    client, auth, merchant, time_machine, monkeypatch
):
    payment = await pay(client, auth)
    time_machine(5)  # the customer approved

    # 1. The worker learns "SUCCESSFUL" and dies half way through booking it
    async def killed(db, payment):
        raise WorkerKilled

    real_book = collection.book_payment
    monkeypatch.setattr(collection, "book_payment", killed)
    with pytest.raises(WorkerKilled):
        await collection.refresh_payment(payment["id"])
    monkeypatch.setattr(collection, "book_payment", real_book)  # a fresh worker

    # 2. All or nothing: no half-booked money, status not changed either
    shown = (await client.get(f"/v1/payments/{payment['id']}", headers=auth)).json()
    assert shown["status"] == "pending"
    assert (await counts())[0] == 0

    # 3. The next worker (or the callback) finishes the job exactly once
    assert await collection.refresh_payment(payment["id"]) == "succeeded"
    await approve_all(client, time_machine)  # the late callback changes nothing
    assert (await counts())[0] == 1
    async with SessionLocal() as db:
        assert await ledger.trial_balance(db) == 0
