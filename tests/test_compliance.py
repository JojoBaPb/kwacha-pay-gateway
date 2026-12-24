import asyncio
import tempfile
import uuid
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import create_async_engine

from app import clock, crypto, models
from app.config import Settings, settings
from app.database import SessionLocal
from app.maintenance import purge
from app.providers import simulator as sim

ADMIN = {"Authorization": "Bearer dev-admin-token"}


async def pay(client, auth, phone="0961234567", amount=10_000):
    body = {"amount": amount, "phone": phone, "reference": "ORDER-1", "description": "Cement"}
    return await client.post(
        "/v1/payments", json=body, headers={**auth, "Idempotency-Key": str(uuid.uuid4())}
    )


async def approve_all(client, time_machine):
    async def courier(url, payload):
        await client.post(urlsplit(url).path, json=payload)

    time_machine(5)
    await sim.send_due_callbacks(courier)


@pytest.fixture
def low_threshold(monkeypatch):
    """1 USD = K1 for these tests, so the AML threshold is K10,000 (easy to reach)."""
    monkeypatch.setattr(settings, "usd_to_zmw_rate", Decimal("1"))


# -------------------------------
# Personal data at rest
# -------------------------------


async def test_phone_numbers_are_encrypted_in_the_database(client, auth):
    payment = (await pay(client, auth)).json()

    async with SessionLocal() as db:
        raw = (
            await db.execute(text("SELECT payer_msisdn_encrypted, payer_hash FROM payments"))
        ).one()
        row = await db.scalar(select(models.Payment))

    assert "961234567" not in raw.payer_msisdn_encrypted
    assert len(raw.payer_hash) == 64
    assert row.payer_msisdn == "260961234567"  # decrypted only when needed
    assert payment["phone"] == "+26096****567"


def test_old_keys_still_decrypt_after_rotation(monkeypatch):
    old_ciphertext = crypto.encrypt("260961234567")
    new_key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "data_encryption_keys", [new_key, *settings.data_encryption_keys])

    assert crypto.decrypt(old_ciphertext) == "260961234567"  # old key still works
    fresh = crypto.encrypt("260961234567")
    assert Fernet(new_key.encode()).decrypt(fresh.encode()) == b"260961234567"  # new key used


def test_production_refuses_the_development_key():
    unsafe = Settings(
        environment="production",
        database_url="postgresql+asyncpg://x/y",
        admin_token="real",
        secret_pepper="real",
        metrics_token="real",
    )
    with pytest.raises(RuntimeError, match="DATA_ENCRYPTION_KEYS"):
        unsafe.check_safe()


# -------------------------------
# Limits
# -------------------------------


async def test_one_payment_cannot_exceed_the_customer_daily_limit(client, auth):
    response = await pay(client, auth, amount=2_000_001)  # K20,000.01
    assert response.status_code == 422
    assert "K20,000.00" in response.text


async def test_a_customer_daily_limit_across_payments(client, auth):
    assert (await pay(client, auth, amount=1_500_000)).status_code == 201
    second = await pay(client, auth, amount=600_000)  # K15,000 + K6,000 > K20,000
    assert second.status_code == 422
    assert "daily limit" in second.text
    assert (await pay(client, auth, phone="0971234567", amount=600_000)).status_code == 201


async def test_failed_payments_do_not_use_up_the_limit(client, auth, time_machine):
    await pay(client, auth, phone="0961230002", amount=1_500_000)  # NOT_ENOUGH_FUNDS
    await approve_all(client, time_machine)
    assert (await pay(client, auth, phone="0961230002", amount=1_500_000)).status_code == 201


async def test_merchant_daily_limit_depends_on_kyc_tier(client, auth, merchant):
    phones = ["0961234567", "0971234567", "0951234567"]
    for phone in phones[:2]:
        assert (await pay(client, auth, phone=phone, amount=2_000_000)).status_code == 201
    third = await pay(client, auth, phone=phones[2], amount=2_000_000)  # K60,000 > K50,000
    assert third.status_code == 422
    assert "basic tier" in third.text

    raised = await client.put(
        f"/v1/admin/merchants/{merchant['id']}/kyc-tier", json={"tier": "standard"}, headers=ADMIN
    )
    assert raised.status_code == 200
    assert (await pay(client, auth, phone=phones[2], amount=2_000_000)).status_code == 201


# -------------------------------
# AML flags
# -------------------------------


async def test_large_transactions_are_flagged_for_review(client, auth, time_machine, low_threshold):
    payment = await pay(client, auth, amount=1_500_000)  # K15,000 >= K10,000
    await approve_all(client, time_machine)

    flags = (await client.get("/v1/admin/compliance/flags", headers=ADMIN)).json()
    assert [f["kind"] for f in flags] == ["large_transaction"]
    assert flags[0]["status"] == "open"
    # The merchant sees nothing about it (tipping off is an offence)
    seen = (await client.get(f"/v1/payments/{payment.json()['id']}", headers=auth)).text
    assert "flag" not in seen and "large_transaction" not in seen


async def test_split_payments_are_flagged_as_possible_structuring(
    client, auth, time_machine, low_threshold
):
    for amount in (600_000, 500_000, 300_000):  # each below K10,000, together above it
        await pay(client, auth, amount=amount)
        await approve_all(client, time_machine)

    flags = (await client.get("/v1/admin/compliance/flags", headers=ADMIN)).json()
    assert [f["kind"] for f in flags] == ["possible_structuring"]  # raised once, not per payment


async def test_flags_are_closed_with_a_note(client, auth, time_machine, low_threshold):
    await pay(client, auth, amount=1_500_000)
    await approve_all(client, time_machine)
    flag = (await client.get("/v1/admin/compliance/flags", headers=ADMIN)).json()[0]

    closed = await client.post(
        f"/v1/admin/compliance/flags/{flag['id']}/close",
        json={"note": "Known wholesale customer, reported to FIC ref 2026/123"},
        headers=ADMIN,
    )
    assert closed.json()["status"] == "closed"
    assert (await client.get("/v1/admin/compliance/flags", headers=ADMIN)).json() == []


# -------------------------------
# Data subject requests and retention
# -------------------------------


async def age_payments(years: int) -> None:
    async with SessionLocal() as db:
        await db.execute(
            update(models.Payment).values(
                created_at=clock.utcnow() - timedelta(days=365 * years + 1)
            )
        )
        await db.commit()


async def test_access_request_lists_a_customers_payments(client, auth):
    await pay(client, auth)
    await pay(client, auth, phone="0971234567")

    found = await client.post(
        "/v1/admin/data-subjects/access", json={"phone": "+260 96 123 4567"}, headers=ADMIN
    )
    assert len(found.json()["payments"]) == 1


async def test_erasure_keeps_records_inside_the_retention_period(client, auth):
    await pay(client, auth)
    answer = (
        await client.post(
            "/v1/admin/data-subjects/erase", json={"phone": "0961234567"}, headers=ADMIN
        )
    ).json()
    assert answer["erased_now"] == 0
    assert answer["kept_for_legal_obligation"] == 1
    assert "10 years" in answer["reason"]


async def test_after_ten_years_the_phone_number_is_erased_but_the_money_record_stays(client, auth):
    payment = (await pay(client, auth)).json()
    await age_payments(11)

    done = await purge()

    assert done["payments_pseudonymised"] == 1
    shown = (await client.get(f"/v1/payments/{payment['id']}", headers=auth)).json()
    assert shown["phone"] == "erased"
    assert shown["amount"] == 10_000  # the financial record is untouched


async def test_purge_deletes_old_idempotency_keys(client, auth):
    await pay(client, auth)
    async with SessionLocal() as db:
        await db.execute(
            update(models.IdempotencyKey).values(expires_at=clock.utcnow() - timedelta(hours=1))
        )
        await db.commit()
    assert (await purge())["idempotency_keys_deleted"] == 1


# -------------------------------
# Audit log
# -------------------------------


async def test_admin_actions_are_audited(client, merchant):
    await client.post(f"/v1/admin/merchants/{merchant['id']}/suspend", headers=ADMIN)

    actions = [e["action"] for e in (await client.get("/v1/admin/audit-log", headers=ADMIN)).json()]
    assert actions[:2] == ["merchant.suspended", "merchant.created"]


async def test_audit_records_cannot_be_changed(client, merchant):
    from app.audit import AuditLogError

    async with SessionLocal() as db:
        entry = await db.scalar(select(models.AuditLog))
        entry.action = "nothing.happened"
        with pytest.raises(AuditLogError):
            await db.flush()


# -------------------------------
# Migration of existing data
# -------------------------------


async def test_migration_encrypts_existing_phone_numbers():
    url = f"sqlite+aiosqlite:///{(Path(tempfile.mkdtemp()) / 'm.db').as_posix()}"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", url)
    await asyncio.to_thread(command.upgrade, cfg, "0009")

    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO merchants (id, public_id, name, email, fee_basis_points) "
                "VALUES (1, 'mer_1', 'Shop', 'a@b.co', 250)"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO payments (public_id, merchant_id, amount_ngwee, fee_ngwee, "
                "payer_msisdn, provider, merchant_reference, description, status) VALUES "
                "('pay_1', 1, 100, 3, '260961234567', 'mtn', 'r', 'd', 'succeeded')"
            )
        )
    await asyncio.to_thread(command.upgrade, cfg, "head")

    async with engine.connect() as conn:
        row = (
            await conn.execute(text("SELECT payer_msisdn_encrypted, payer_hash FROM payments"))
        ).one()
    await engine.dispose()
    assert crypto.decrypt(row.payer_msisdn_encrypted) == "260961234567"
    assert row.payer_hash == crypto.fingerprint("260961234567")
