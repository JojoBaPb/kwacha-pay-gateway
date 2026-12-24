import pytest
from sqlalchemy import select

from app import models
from app.config import Settings
from app.database import SessionLocal

ADMIN = {"Authorization": "Bearer dev-admin-token"}


async def onboard(client, **extra):
    body = {"name": "Chanda's Hardware", "email": "chanda@example.com", **extra}
    return await client.post("/v1/admin/merchants", json=body, headers=ADMIN)


def as_merchant(api_key: str) -> dict:
    return {"Authorization": f"Bearer {api_key}"}


# -------------------------------
# Onboarding
# -------------------------------


async def test_admin_can_onboard_a_merchant(client):
    response = await onboard(client)

    assert response.status_code == 201
    body = response.json()
    assert body["id"].startswith("mer_")
    assert body["api_key"].startswith("kp_test_")
    assert body["fee_basis_points"] == 250  # the default


async def test_custom_fee(client):
    assert (await onboard(client, fee_basis_points=150)).json()["fee_basis_points"] == 150
    assert (await onboard(client, fee_basis_points=5000)).status_code == 422  # max 10%


async def test_onboarding_needs_the_admin_token(client):
    body = {"name": "Shop", "email": "shop@example.com"}
    assert (await client.post("/v1/admin/merchants", json=body)).status_code == 401
    wrong = {"Authorization": "Bearer guess"}
    assert (await client.post("/v1/admin/merchants", json=body, headers=wrong)).status_code == 401


async def test_bad_emails_are_refused(client):
    assert (await onboard(client, email="not-an-email")).status_code == 422


# -------------------------------
# API keys
# -------------------------------


async def test_a_merchant_uses_its_key_to_call_the_api(client):
    created = (await onboard(client)).json()

    me = await client.get("/v1/me", headers=as_merchant(created["api_key"]))

    assert me.status_code == 200
    assert me.json()["id"] == created["id"]


async def test_keys_are_stored_only_as_fingerprints(client):
    created = (await onboard(client)).json()
    async with SessionLocal() as db:
        key = await db.scalar(select(models.ApiKey))

    assert created["api_key"] not in key.key_hash
    assert len(key.key_hash) == 64
    assert key.prefix == created["api_key"][:12]


async def test_unknown_keys_are_refused(client):
    assert (await client.get("/v1/me")).status_code == 401
    assert (await client.get("/v1/me", headers=as_merchant("kp_test_nope"))).status_code == 401


async def test_revoked_keys_stop_working_immediately(client):
    created = (await onboard(client)).json()
    extra = (
        await client.post(f"/v1/admin/merchants/{created['id']}/api-keys", headers=ADMIN)
    ).json()

    await client.delete(f"/v1/admin/api-keys/{extra['id']}", headers=ADMIN)

    assert (await client.get("/v1/me", headers=as_merchant(extra["api_key"]))).status_code == 401
    # The first key still works (that's how you rotate keys without downtime)
    assert (await client.get("/v1/me", headers=as_merchant(created["api_key"]))).status_code == 200


async def test_suspended_merchants_are_locked_out(client):
    created = (await onboard(client)).json()
    await client.post(f"/v1/admin/merchants/{created['id']}/suspend", headers=ADMIN)

    response = await client.get("/v1/me", headers=as_merchant(created["api_key"]))
    assert response.status_code == 403


# -------------------------------
# Ledger account
# -------------------------------


async def test_a_new_merchant_starts_with_a_zero_balance(client):
    created = (await onboard(client)).json()

    balance = await client.get("/v1/balance", headers=as_merchant(created["api_key"]))

    assert balance.json() == {"ngwee": 0, "display": "K0.00"}


def test_production_refuses_default_secrets():
    unsafe = Settings(environment="production", database_url="postgresql+asyncpg://x/y")
    with pytest.raises(RuntimeError, match="ADMIN_TOKEN"):
        unsafe.check_safe()
