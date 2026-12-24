import asyncio
import uuid
from urllib.parse import urlsplit

import pytest
from sqlalchemy import select

from app import ledger, models, worker
from app.database import SessionLocal
from app.money import Money
from app.providers import simulator as sim


async def paid(client, auth, time_machine, phone="0961234567", amount=10_000):
    """A succeeded payment (K100.00 by default, merchant gets K97.50)."""
    body = {"amount": amount, "phone": phone, "reference": "ORDER-1", "description": "Cement"}
    payment = (
        await client.post(
            "/v1/payments", json=body, headers={**auth, "Idempotency-Key": str(uuid.uuid4())}
        )
    ).json()

    async def courier(url, payload):
        await client.post(urlsplit(url).path, json=payload)

    time_machine(5)
    await sim.send_due_callbacks(courier)
    return payment


async def refund(client, auth, payment, key=None, **body):
    headers = {**auth, "Idempotency-Key": key or str(uuid.uuid4())}
    return await client.post(f"/v1/payments/{payment['id']}/refunds", json=body, headers=headers)


async def balances(merchant) -> tuple[Money, Money]:
    """(merchant balance, refund hold)"""
    async with SessionLocal() as db:
        row = await db.scalar(
            select(models.Merchant).where(models.Merchant.public_id == merchant["id"])
        )
        balance = await ledger.balance(db, ledger.merchant_balance(row.id))
        try:
            hold = await ledger.balance(db, ledger.merchant_refund_hold(row.id))
        except ledger.LedgerError:
            hold = Money(0)
        return balance, hold


async def finish_refunds(time_machine):
    time_machine(5)
    await worker.run_cycle()


# -------------------------------
# The whole journey
# -------------------------------


async def test_a_partial_refund_from_hold_to_done(client, auth, merchant, time_machine):
    payment = await paid(client, auth, time_machine)

    created = await refund(client, auth, payment, amount=4_000, reason="Returned 1 bag")
    assert created.status_code == 201
    body = created.json()
    assert body["id"].startswith("ref_")
    assert body["status"] == "created"

    # 1. Money is on hold straight away
    assert await balances(merchant) == (Money(5_750), Money(4_000))
    current = (await client.get(f"/v1/refunds/{body['id']}", headers=auth)).json()
    assert current["status"] == "pending"  # sent to the provider in the background

    # 2. The provider confirms: the money leaves through MTN
    await finish_refunds(time_machine)
    done = (await client.get(f"/v1/refunds/{body['id']}", headers=auth)).json()
    assert done["status"] == "succeeded"
    assert done["provider_receipt"] is not None
    assert await balances(merchant) == (Money(5_750), Money(0))

    async with SessionLocal() as db:
        assert await ledger.balance(db, ledger.provider_clearing("mtn")) == Money(6_000)
        assert await ledger.balance(db, ledger.PLATFORM_FEES) == Money(250)  # fee kept
        assert await ledger.trial_balance(db) == 0

    shown = (await client.get(f"/v1/payments/{payment['id']}", headers=auth)).json()
    assert shown["amount_refunded"] == 4_000


async def test_leaving_the_amount_out_refunds_everything_that_is_left(
    client, auth, merchant, time_machine
):
    payment = await paid(client, auth, time_machine, amount=20_000)  # merchant gets K195.00
    # Our fee isn't refunded, so a full refund needs more balance than this payment left
    # behind. A second sale gives the merchant enough.
    await paid(client, auth, time_machine, amount=20_000)
    await refund(client, auth, payment, amount=5_000)

    rest = (await refund(client, auth, payment)).json()

    assert rest["amount"] == 15_000


# -------------------------------
# Rules
# -------------------------------


async def test_you_cannot_refund_more_than_was_paid(client, auth, time_machine):
    payment = await paid(client, auth, time_machine, amount=20_000)
    await refund(client, auth, payment, amount=15_000)

    too_much = await refund(client, auth, payment, amount=6_000)

    assert too_much.status_code == 422
    assert "K50.00" in too_much.text  # tells you what's left


async def test_only_succeeded_payments_can_be_refunded(client, auth, time_machine):
    failed = await paid(client, auth, time_machine, phone="0961230002")  # NOT_ENOUGH_FUNDS
    assert (await refund(client, auth, failed)).status_code == 422


async def test_the_merchant_balance_must_cover_the_refund(client, auth, time_machine):
    # K100.00 paid, but only K97.50 reached the merchant (fee), so a full refund doesn't fit
    payment = await paid(client, auth, time_machine)
    response = await refund(client, auth, payment, amount=10_000)
    assert response.status_code == 422
    assert "balance is too low" in response.text


async def test_refunds_need_an_idempotency_key_and_replay(client, auth, merchant, time_machine):
    payment = await paid(client, auth, time_machine)
    no_key = await client.post(
        f"/v1/payments/{payment['id']}/refunds", json={"amount": 1_000}, headers=auth
    )
    assert no_key.status_code == 400

    first = await refund(client, auth, payment, key="refund-once", amount=1_000)
    again = await refund(client, auth, payment, key="refund-once", amount=1_000)
    assert again.headers["idempotent-replayed"] == "true"
    assert again.json()["id"] == first.json()["id"]
    assert await balances(merchant) == (Money(8_750), Money(1_000))  # held once


async def test_two_refunds_at_once_cannot_spend_the_same_money(
    client, auth, merchant, time_machine
):
    payment = await paid(client, auth, time_machine)  # merchant balance K97.50

    responses = await asyncio.gather(
        refund(client, auth, payment, amount=6_000), refund(client, auth, payment, amount=6_000)
    )

    # One wins. The other is refused: 422 if it saw the new balance, 409 if it lost the race
    # (it can retry safely). This failed before stage 10 added optimistic locking.
    codes = sorted(r.status_code for r in responses)
    assert codes[0] == 201
    assert codes[1] in (409, 422)
    balance, hold = await balances(merchant)
    assert balance.ngwee >= 0
    assert hold == Money(6_000)


async def test_other_merchants_cannot_refund_or_see_my_refunds(client, auth, time_machine):
    payment = await paid(client, auth, time_machine)
    mine = (await refund(client, auth, payment, amount=1_000)).json()
    other = (
        await client.post(
            "/v1/admin/merchants",
            json={"name": "Mwila Foods", "email": "mwila@example.com"},
            headers={"Authorization": "Bearer dev-admin-token"},
        )
    ).json()
    their_auth = {"Authorization": f"Bearer {other['api_key']}"}

    assert (await refund(client, their_auth, payment, amount=1_000)).status_code == 404
    assert (await client.get(f"/v1/refunds/{mine['id']}", headers=their_auth)).status_code == 404


# -------------------------------
# When the provider says no
# -------------------------------


async def test_a_failed_refund_gives_the_money_back_to_the_merchant(
    client, auth, merchant, time_machine
):
    payment = await paid(client, auth, time_machine, phone="0961230009")  # can't receive refunds
    created = (await refund(client, auth, payment, amount=3_000)).json()
    assert await balances(merchant) == (Money(6_750), Money(3_000))

    await finish_refunds(time_machine)

    done = (await client.get(f"/v1/refunds/{created['id']}", headers=auth)).json()
    assert (done["status"], done["failure_reason"]) == ("failed", "PAYEE_NOT_ALLOWED_TO_RECEIVE")
    assert await balances(merchant) == (Money(9_750), Money(0))  # hold released
    shown = (await client.get(f"/v1/payments/{payment['id']}", headers=auth)).json()
    assert shown["amount_refunded"] == 0  # failed refunds don't count


@pytest.mark.parametrize("event_type", ["refund.succeeded"])
async def test_refunds_send_webhooks(client, auth, time_machine, event_type):
    payment = await paid(client, auth, time_machine)
    await refund(client, auth, payment, amount=1_000)
    await finish_refunds(time_machine)

    async with SessionLocal() as db:
        types = list(await db.scalars(select(models.OutboxEvent.type)))
    assert event_type in types
