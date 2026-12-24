"""End to end: create -> prompt -> customer answers -> callback/poll -> ledger."""

import uuid
from urllib.parse import urlsplit

import pytest
from sqlalchemy import func, select

from app import collection, ledger, models, worker
from app.database import SessionLocal
from app.money import Money
from app.providers import PENDING, ProviderStatus
from app.providers import simulator as sim


async def pay(client, auth, phone="0961234567", amount=10_000):
    body = {"amount": amount, "phone": phone, "reference": "ORDER-1", "description": "Cement"}
    headers = {**auth, "Idempotency-Key": str(uuid.uuid4())}
    response = await client.post("/v1/payments", json=body, headers=headers)
    assert response.status_code == 201
    return response.json()


async def status_of(client, auth, payment):
    return (await client.get(f"/v1/payments/{payment['id']}", headers=auth)).json()


def courier(client):
    """Delivers the simulator's callbacks to our API (in memory)."""

    async def post(url: str, body: dict) -> None:
        await client.post(urlsplit(url).path, json=body)

    return post


async def deliver_callbacks(client) -> int:
    return await sim.send_due_callbacks(courier(client))


async def merchant_balance(merchant) -> Money:
    async with SessionLocal() as db:
        row = await db.scalar(
            select(models.Merchant).where(models.Merchant.public_id == merchant["id"])
        )
        return await ledger.balance(db, ledger.merchant_balance(row.id))


async def journal_entries() -> int:
    async with SessionLocal() as db:
        return await db.scalar(select(func.count()).select_from(models.JournalEntry))


# -------------------------------
# Happy path
# -------------------------------


async def test_a_payment_goes_from_created_to_succeeded_and_is_booked(
    client, auth, merchant, time_machine
):
    payment = await pay(client, auth)
    assert (await status_of(client, auth, payment))["status"] == "pending"  # prompt sent

    time_machine(5)  # the customer approves on their phone
    assert await deliver_callbacks(client) == 1

    final = await status_of(client, auth, payment)
    assert final["status"] == "succeeded"
    assert final["provider_receipt"] is not None
    assert [e["to_status"] for e in final["events"]] == ["created", "pending", "succeeded"]

    # K100.00 at 2.5%: merchant gets K97.50, we keep K2.50, MTN holds K100.00 for us
    assert await merchant_balance(merchant) == Money(9_750)
    async with SessionLocal() as db:
        assert await ledger.balance(db, ledger.PLATFORM_FEES) == Money(250)
        assert await ledger.balance(db, ledger.provider_clearing("mtn")) == Money(10_000)
        assert await ledger.trial_balance(db) == 0


# -------------------------------
# Things that go wrong
# -------------------------------


@pytest.mark.parametrize(
    ("phone", "reason"),
    [
        ("0961230002", "NOT_ENOUGH_FUNDS"),
        ("0961230003", "APPROVAL_REJECTED"),
        ("0961230008", "PAYER_NOT_FOUND"),
    ],
)
async def test_refused_payments_fail_and_book_nothing(
    client, auth, merchant, time_machine, phone, reason
):
    payment = await pay(client, auth, phone=phone)
    time_machine(5)
    await deliver_callbacks(client)

    final = await status_of(client, auth, payment)
    assert (final["status"], final["failure_reason"]) == ("failed", reason)
    assert await journal_entries() == 0
    assert await merchant_balance(merchant) == Money(0)


async def test_a_duplicate_callback_books_the_money_only_once(client, auth, merchant, time_machine):
    payment = await pay(client, auth, phone="0961230006")
    time_machine(5)
    assert await deliver_callbacks(client) == 2

    assert (await status_of(client, auth, payment))["status"] == "succeeded"
    assert await journal_entries() == 1
    assert await merchant_balance(merchant) == Money(9_750)


async def test_a_lost_callback_is_caught_by_polling(client, auth, time_machine):
    payment = await pay(client, auth, phone="0961230005")
    time_machine(5)
    assert await deliver_callbacks(client) == 0  # the callback never comes
    assert (await status_of(client, auth, payment))["status"] == "pending"

    time_machine(10)
    done = await worker.run_cycle()

    assert done["polled"] == 1
    assert (await status_of(client, auth, payment))["status"] == "succeeded"


async def test_an_unanswered_prompt_fails_after_the_approval_window(client, auth, time_machine):
    payment = await pay(client, auth, phone="0961230004")
    time_machine(60)
    await deliver_callbacks(client)
    assert (await status_of(client, auth, payment))["status"] == "pending"

    time_machine(250)  # past MTN's 5-minute window
    await deliver_callbacks(client)

    final = await status_of(client, auth, payment)
    assert (final["status"], final["failure_reason"]) == ("failed", "COULD_NOT_PERFORM_TRANSACTION")


async def test_when_the_provider_is_down_the_worker_retries_then_gives_up(
    client, auth, time_machine
):
    payment = await pay(client, auth, phone="0961230007")
    assert (await status_of(client, auth, payment))["status"] == "created"  # couldn't send

    time_machine(30)
    assert (await worker.run_cycle())["submitted"] == 1  # retried, still down
    assert (await status_of(client, auth, payment))["status"] == "created"

    time_machine(300)
    await worker.run_cycle()
    final = await status_of(client, auth, payment)
    assert (final["status"], final["failure_reason"]) == ("failed", "PROVIDER_UNAVAILABLE")


async def test_a_provider_that_never_answers_expires_the_payment(
    client, auth, time_machine, monkeypatch
):
    class SilentProvider:
        async def get_status(self, reference_id):
            return ProviderStatus(PENDING)

    payment = await pay(client, auth)
    monkeypatch.setattr(collection, "get_provider", lambda name: SilentProvider())

    time_machine(7 * 60)
    await worker.run_cycle()

    final = await status_of(client, auth, payment)
    assert (final["status"], final["failure_reason"]) == ("expired", "NO_ANSWER_FROM_PROVIDER")


# -------------------------------
# Callbacks can't be trusted
# -------------------------------


async def test_a_forged_success_callback_changes_nothing(client, auth, merchant):
    payment = await pay(client, auth)
    forged = {"status": "SUCCESSFUL", "amount": "100.00", "externalId": payment["id"]}

    response = await client.post(f"/v1/providers/mtn/callbacks/{payment['id']}", json=forged)

    assert response.status_code == 200
    assert (await status_of(client, auth, payment))["status"] == "pending"  # MTN says pending
    assert await merchant_balance(merchant) == Money(0)


async def test_callbacks_for_unknown_payments_or_the_wrong_provider(client, auth):
    payment = await pay(client, auth)  # an MTN payment
    assert (await client.put("/v1/providers/mtn/callbacks/pay_nope", json={})).status_code == 404
    wrong = await client.put(f"/v1/providers/airtel/callbacks/{payment['id']}", json={})
    assert wrong.status_code == 404


async def test_mtn_may_call_back_with_put_or_post(client, auth, time_machine):
    payment = await pay(client, auth)
    time_machine(5)
    response = await client.put(f"/v1/providers/mtn/callbacks/{payment['id']}", json={})
    assert response.json() == {"received": True, "final": True}


# -------------------------------
# The books always balance
# -------------------------------


async def test_many_payments_keep_the_books_balanced(client, auth, merchant, time_machine):
    phones = ["0961234567", "0971234567", "0951234567", "0961230002", "0961230006"]
    for n, phone in enumerate(phones):
        await pay(client, auth, phone=phone, amount=10_000 + n * 1_234)
    time_machine(5)
    await deliver_callbacks(client)

    async with SessionLocal() as db:
        assert await ledger.trial_balance(db) == 0
        # Three providers were used, each has its own clearing account
        for provider in ("mtn", "airtel", "zamtel"):
            assert (await ledger.balance(db, ledger.provider_clearing(provider))).is_positive()
