import uuid
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlsplit

import pytest
from sqlalchemy import delete, select, update

from app import clock, ledger, models, reconciliation, worker
from app.database import SessionLocal
from app.money import Money
from app.providers import simulator as sim

ADMIN = {"Authorization": "Bearer dev-admin-token"}
DAY = date(2026, 11, 12)  # a Thursday


@pytest.fixture
def at_ten(monkeypatch):
    """The whole app believes it's 10:00 UTC on DAY (so no test can cross midnight)."""
    state = {"now": datetime(2026, 11, 12, 10, 0, tzinfo=UTC)}
    monkeypatch.setattr(clock, "utcnow", lambda: state["now"])

    def jump(seconds):
        state["now"] += timedelta(seconds=seconds)

    return jump


async def paid(client, auth, at_ten, phone="0961234567", amount=10_000):
    body = {"amount": amount, "phone": phone, "reference": "ORDER-1", "description": "Cement"}
    payment = (
        await client.post(
            "/v1/payments", json=body, headers={**auth, "Idempotency-Key": str(uuid.uuid4())}
        )
    ).json()

    async def courier(url, payload):
        await client.post(urlsplit(url).path, json=payload)

    at_ten(5)
    await sim.send_due_callbacks(courier)
    return payment


async def run(client):
    response = await client.post(f"/v1/admin/reconciliation?provider=mtn&day={DAY}", headers=ADMIN)
    assert response.status_code == 201
    return response.json()


async def reference_of(payment_id: str) -> str:
    async with SessionLocal() as db:
        return await db.scalar(
            select(models.Payment.provider_reference).where(models.Payment.public_id == payment_id)
        )


# -------------------------------
# Matching
# -------------------------------


async def test_a_clean_day_matches_everything(client, auth, at_ten):
    await paid(client, auth, at_ten)
    await paid(client, auth, at_ten, phone="0961230002")  # failed on both sides: also a match
    await paid(client, auth, at_ten, amount=25_000)

    report = await run(client)

    assert report["matched"] == 3
    assert report["breaks_found"] == 0
    assert report["ledger_balanced"] is True


async def test_refunds_are_reconciled_too(client, auth, at_ten):
    payment = await paid(client, auth, at_ten)
    await client.post(
        f"/v1/payments/{payment['id']}/refunds",
        json={"amount": 2_000},
        headers={**auth, "Idempotency-Key": str(uuid.uuid4())},
    )
    at_ten(5)
    await worker.run_cycle()

    report = await run(client)
    assert (report["matched"], report["breaks_found"]) == (2, 0)


async def test_money_the_provider_moved_that_we_never_recorded(client, auth, at_ten):
    async with SessionLocal() as db:
        db.add(
            models.SimTransaction(
                provider="mtn",
                reference_id="ghost-1",
                external_id="pay_ghost",
                msisdn="260961234567",
                amount_ngwee=5_000,
                scenario="approved",
                status="SUCCESSFUL",
                created_at=clock.utcnow(),
                decide_at=clock.utcnow(),
            )
        )
        await db.commit()

    breaks = (await run(client))["breaks"]
    assert [(b["kind"], b["provider_reference"]) for b in breaks] == [
        ("missing_internally", "ghost-1")
    ]


async def test_a_late_success_is_caught(client, auth, at_ten):
    # We told the merchant "failed", but the provider took the customer's money.
    payment = await paid(client, auth, at_ten)
    async with SessionLocal() as db:
        await db.execute(
            update(models.Payment)
            .where(models.Payment.public_id == payment["id"])
            .values(status="failed")
        )
        await db.commit()

    breaks = (await run(client))["breaks"]
    assert breaks[0]["kind"] == "status_mismatch"
    assert (breaks[0]["our_status"], breaks[0]["provider_status"]) == ("FAILED", "SUCCESSFUL")


async def test_amount_mismatches(client, auth, at_ten):
    payment = await paid(client, auth, at_ten)
    reference = await reference_of(payment["id"])
    async with SessionLocal() as db:
        await db.execute(
            update(models.SimTransaction)
            .where(models.SimTransaction.reference_id == reference)
            .values(amount_ngwee=9_000)
        )
        await db.commit()

    item = (await run(client))["breaks"][0]
    assert (item["kind"], item["our_amount"], item["provider_amount"]) == (
        "amount_mismatch",
        10_000,
        9_000,
    )


async def test_successes_the_provider_never_heard_of(client, auth, at_ten):
    payment = await paid(client, auth, at_ten)
    reference = await reference_of(payment["id"])
    async with SessionLocal() as db:
        await db.execute(
            delete(models.SimTransaction).where(models.SimTransaction.reference_id == reference)
        )
        await db.commit()

    assert (await run(client))["breaks"][0]["kind"] == "missing_at_provider"


async def test_breaks_are_resolved_with_a_note(client, auth, at_ten):
    payment = await paid(client, auth, at_ten)
    reference = await reference_of(payment["id"])
    async with SessionLocal() as db:
        await db.execute(
            delete(models.SimTransaction).where(models.SimTransaction.reference_id == reference)
        )
        await db.commit()
    item = (await run(client))["breaks"][0]

    resolved = await client.post(
        f"/v1/admin/reconciliation/breaks/{item['id']}/resolve",
        json={"note": "MTN confirmed by email, their report was late"},
        headers=ADMIN,
    )
    assert resolved.json()["resolved"] is True


async def test_reconciliation_is_admin_only(client, auth):
    assert (await client.post("/v1/admin/reconciliation", headers=auth)).status_code == 401


# -------------------------------
# Safeguarding
# -------------------------------


async def test_customer_money_is_covered(client, auth, at_ten):
    await paid(client, auth, at_ten)
    report = (await client.get("/v1/admin/safeguarding", headers=ADMIN)).json()
    assert report == {
        "held_at_providers": 10_000,
        "owed_to_merchants": 9_750,
        "surplus": 250,  # our fee
        "ok": True,
    }


async def test_a_shortfall_is_reported(client, auth, merchant, at_ten):
    await paid(client, auth, at_ten)
    # A (wrong) manual entry that moves our fee income into what we owe the merchant
    # twice over: the books still balance, but customer money is no longer covered.
    async with SessionLocal() as db:
        row = await db.scalar(
            select(models.Merchant).where(models.Merchant.public_id == merchant["id"])
        )
        await ledger.post(
            db,
            ledger.JournalDraft("manual_adjustment", "adj-1")
            .debit(ledger.PLATFORM_FEES, Money(1_000))
            .credit(ledger.merchant_balance(row.id), Money(1_000)),
        )
        await db.commit()

    report = (await client.get("/v1/admin/safeguarding", headers=ADMIN)).json()
    assert report["ok"] is False
    assert report["surplus"] == -750


# -------------------------------
# Settlement deadlines
# -------------------------------


@pytest.mark.parametrize(
    ("start", "settle_by"),
    [
        (date(2026, 11, 12), date(2026, 11, 16)),  # Thursday -> Monday (weekend skipped)
        (date(2026, 11, 13), date(2026, 11, 17)),  # Friday -> Tuesday
        (date(2026, 12, 23), date(2026, 12, 28)),  # Wednesday -> Monday (Christmas skipped)
        (date(2026, 7, 2), date(2026, 7, 8)),  # Thursday -> Wednesday (Heroes and Unity Day)
    ],
)
def test_business_days_skip_weekends_and_public_holidays(start, settle_by):
    assert reconciliation.add_business_days(start, 2) == settle_by


async def test_settlement_report_flags_overdue_balances(client, auth, merchant, at_ten):
    await paid(client, auth, at_ten)

    on_time = (await client.get("/v1/admin/settlements?as_of=2026-11-16", headers=ADMIN)).json()
    late = (await client.get("/v1/admin/settlements?as_of=2026-11-17", headers=ADMIN)).json()

    assert on_time[0]["settle_by"] == "2026-11-16"
    assert on_time[0]["owed_display"] == "K97.50"
    assert on_time[0]["overdue"] is False
    assert late[0]["overdue"] is True
