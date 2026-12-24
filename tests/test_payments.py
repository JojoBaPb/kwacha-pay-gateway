import uuid

import pytest

from app import models, payments
from app.payments import InvalidTransition

K150 = 15_000

NEW_PAYMENT = {
    "amount": K150,
    "phone": "0961234567",
    "reference": "ORDER-1001",
    "description": "Cement x3",
}


async def create(client, auth, **changes):
    headers = {**auth, "Idempotency-Key": str(uuid.uuid4())}
    return await client.post("/v1/payments", json={**NEW_PAYMENT, **changes}, headers=headers)


# -------------------------------
# Creating payments
# -------------------------------


async def test_a_new_payment_starts_as_created_with_its_fee_shown(client, auth):
    response = await create(client, auth)

    assert response.status_code == 201
    body = response.json()
    assert body["id"].startswith("pay_")
    assert body["status"] == "created"
    assert body["amount"] == 15_000
    assert body["fee"] == 375  # 2.5% of K150.00 = K3.75
    assert body["net"] == 14_625
    assert body["amount_display"] == "K150.00"
    assert body["fee_display"] == "K3.75"
    assert body["events"][0]["to_status"] == "created"


async def test_the_phone_number_is_masked_in_responses(client, auth):
    body = (await create(client, auth)).json()
    assert body["phone"] == "+26096****567"


async def test_provider_comes_from_the_prefix_unless_given(client, auth):
    assert (await create(client, auth, phone="0971234567")).json()["provider"] == "airtel"
    assert (await create(client, auth, phone="0951234567")).json()["provider"] == "zamtel"
    # Number portability: the merchant knows this MTN-prefixed customer moved to Airtel
    moved = await create(client, auth, phone="0961234567", provider="airtel")
    assert moved.json()["provider"] == "airtel"


@pytest.mark.parametrize(
    "changes",
    [
        {"amount": 99},  # below K1.00
        {"amount": 150.5},  # not whole ngwee
        {"phone": "0211234567"},  # landline
        {"phone": "0981234567"},  # Beeline: no mobile money support (yet)
        {"provider": "mpesa"},
        {"description": "x" * 129},  # MTN's 128-character limit
        {"reference": ""},
    ],
)
async def test_bad_payments_are_refused(client, auth, changes):
    assert (await create(client, auth, **changes)).status_code == 422


async def test_payments_need_an_api_key(client):
    assert (await client.post("/v1/payments", json=NEW_PAYMENT)).status_code == 401


# -------------------------------
# Reading payments
# -------------------------------


async def test_get_and_list(client, auth):
    first = (await create(client, auth, reference="A")).json()
    second = (await create(client, auth, reference="B")).json()

    assert (await client.get(f"/v1/payments/{first['id']}", headers=auth)).json()[
        "reference"
    ] == "A"
    listed = (await client.get("/v1/payments", headers=auth)).json()
    assert [p["id"] for p in listed] == [second["id"], first["id"]]  # newest first


async def test_merchants_cannot_see_each_others_payments(client, auth):
    mine = (await create(client, auth)).json()
    other = (
        await client.post(
            "/v1/admin/merchants",
            json={"name": "Mwila Foods", "email": "mwila@example.com"},
            headers={"Authorization": "Bearer dev-admin-token"},
        )
    ).json()
    their_auth = {"Authorization": f"Bearer {other['api_key']}"}

    response = await client.get(f"/v1/payments/{mine['id']}", headers=their_auth)

    assert response.status_code == 404  # not 403: we don't even confirm it exists
    assert (await client.get("/v1/payments", headers=their_auth)).json() == []


# -------------------------------
# State machine
# -------------------------------


def new_payment(status=payments.CREATED) -> models.Payment:
    """A payment that only lives in memory (enough to exercise the state machine)."""
    return models.Payment(
        public_id="pay_test",
        merchant_id=1,
        amount_ngwee=10_000,
        fee_ngwee=250,
        currency="ZMW",
        merchant_reference="ORDER-1",
        provider="mtn",
        status=status,
        events=[],
    )


def test_the_happy_path():
    payment = new_payment()
    payments.transition(payment, payments.PENDING, "sent to provider")
    payments.transition(payment, payments.SUCCEEDED, "provider confirmed")

    assert payment.status == "succeeded"
    assert payment.completed_at is not None
    assert [e.to_status for e in payment.events] == ["pending", "succeeded"]


@pytest.mark.parametrize("final", [payments.SUCCEEDED, payments.FAILED, payments.EXPIRED])
def test_final_states_never_change(final):
    payment = new_payment(final)
    for target in payments.ALLOWED_TRANSITIONS:
        with pytest.raises(InvalidTransition):
            payments.transition(payment, target)


def test_a_payment_cannot_succeed_without_being_sent_first():
    with pytest.raises(InvalidTransition):
        payments.transition(new_payment(), payments.SUCCEEDED)


def test_failures_keep_their_reason():
    payment = new_payment(payments.PENDING)
    payments.transition(payment, payments.FAILED, "NOT_ENOUGH_FUNDS")
    assert payment.failure_reason == "NOT_ENOUGH_FUNDS"
