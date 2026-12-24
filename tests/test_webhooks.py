import json
import uuid
from urllib.parse import urlsplit

import pytest
from sqlalchemy import select

from app import models, webhooks, worker
from app.config import settings
from app.database import SessionLocal
from app.providers import simulator as sim


class FakeMerchantServer:
    """Stands in for the merchant's webhook endpoint and records what it receives."""

    def __init__(self, answers=None):
        self.received: list[tuple[dict, str]] = []
        self.answers = list(answers or [])  # status codes to return, then 200 forever

    async def post(self, url, headers, body) -> int:
        self.received.append((headers, body))
        return self.answers.pop(0) if self.answers else 200


async def set_endpoint(client, auth, url="https://shop.example.com/hooks"):
    response = await client.put("/v1/webhook-endpoint", json={"url": url}, headers=auth)
    return response


async def paid(client, auth, time_machine, phone="0961234567"):
    """Creates a payment and lets the customer approve it."""
    body = {"amount": 10_000, "phone": phone, "reference": "ORDER-1", "description": "Cement"}
    created = await client.post(
        "/v1/payments", json=body, headers={**auth, "Idempotency-Key": str(uuid.uuid4())}
    )

    async def courier(url, payload):
        await client.post(urlsplit(url).path, json=payload)

    time_machine(5)
    await sim.send_due_callbacks(courier)
    return created.json()


# -------------------------------
# Endpoint settings
# -------------------------------


async def test_setting_an_endpoint_returns_a_secret_once(client, auth):
    created = (await set_endpoint(client, auth)).json()
    assert created["secret"].startswith("whsec_")

    shown = (await client.get("/v1/webhook-endpoint", headers=auth)).json()
    assert shown["url"] == "https://shop.example.com/hooks"
    assert shown["secret_hint"].endswith("...")
    assert shown["secret_hint"] != created["secret"]


@pytest.mark.parametrize(
    "url",
    [
        "http://shop.example.com/hooks",  # not https
        "https://localhost/hooks",
        "https://169.254.169.254/latest/meta-data",  # cloud metadata (classic SSRF target)
        "https://10.0.0.5/hooks",
        "ftp://shop.example.com/hooks",
    ],
)
async def test_production_refuses_dangerous_webhook_urls(client, auth, monkeypatch, url):
    monkeypatch.setattr(settings, "environment", "production")
    assert (await set_endpoint(client, auth, url)).status_code == 422


# -------------------------------
# Outbox
# -------------------------------


async def test_status_changes_queue_events_in_the_same_transaction(client, auth, time_machine):
    payment = await paid(client, auth, time_machine)

    async with SessionLocal() as db:
        events = list(await db.scalars(select(models.OutboxEvent).order_by(models.OutboxEvent.id)))
    assert [e.type for e in events] == ["payment.pending", "payment.succeeded"]
    data = json.loads(events[1].payload)["data"]
    assert data["id"] == payment["id"]
    assert data["net"] == 9_750
    assert data["provider_receipt"] is not None
    assert "phone" not in data  # data minimisation: merchants don't need it here


# -------------------------------
# Delivery
# -------------------------------


async def test_webhooks_arrive_signed(client, auth, time_machine):
    secret = (await set_endpoint(client, auth)).json()["secret"]
    await paid(client, auth, time_machine)
    shop = FakeMerchantServer()

    done = await worker.run_cycle(post_webhook=shop.post)

    assert done["webhooks_delivered"] == 2
    headers, body = shop.received[-1]
    assert json.loads(body)["type"] == "payment.succeeded"
    assert webhooks.verify(secret, headers, body)


async def test_signatures_catch_tampering_and_replays(client, auth, time_machine):
    secret = (await set_endpoint(client, auth)).json()["secret"]
    await paid(client, auth, time_machine)
    shop = FakeMerchantServer()
    await worker.run_cycle(post_webhook=shop.post)
    headers, body = shop.received[-1]

    assert not webhooks.verify(secret, headers, body.replace("9750", "99750"))  # changed body
    assert not webhooks.verify("whsec_" + "A" * 32, headers, body)  # wrong secret
    later = int(headers["webhook-timestamp"]) + 600
    assert not webhooks.verify(secret, headers, body, now=later)  # replayed 10 minutes later


async def test_failed_deliveries_are_retried_with_backoff(client, auth, time_machine):
    await set_endpoint(client, auth)
    await paid(client, auth, time_machine)
    shop = FakeMerchantServer(answers=[500, 503])  # first two tries fail

    first = await worker.run_cycle(post_webhook=shop.post)
    assert first["webhooks_retrying"] == 2
    assert (await worker.run_cycle(post_webhook=shop.post))["webhooks_delivered"] == 0  # too soon

    time_machine(10)  # past the 5-second backoff
    assert (await worker.run_cycle(post_webhook=shop.post))["webhooks_delivered"] == 2


async def test_after_two_days_of_failures_an_event_is_dead_lettered_and_can_be_resent(
    client, auth, time_machine
):
    await set_endpoint(client, auth)
    await paid(client, auth, time_machine)
    broken = FakeMerchantServer(answers=[500] * 100)

    for _ in range(webhooks.MAX_ATTEMPTS):
        await worker.run_cycle(post_webhook=broken.post)
        time_machine(2 * 24 * 3600)  # jump past any backoff

    failed = (await client.get("/v1/webhook-events?status=failed", headers=auth)).json()
    assert len(failed) == 2
    assert failed[0]["attempts"] == webhooks.MAX_ATTEMPTS

    resent = await client.post(f"/v1/webhook-events/{failed[0]['id']}/resend", headers=auth)
    assert resent.json()["status"] == "pending"
    fixed = FakeMerchantServer()
    assert (await worker.run_cycle(post_webhook=fixed.post))["webhooks_delivered"] == 1


async def test_without_an_endpoint_events_are_marked_no_endpoint(client, auth, time_machine):
    await paid(client, auth, time_machine)
    done = await worker.run_cycle(post_webhook=FakeMerchantServer().post)
    assert done["webhooks_no_endpoint"] == 2


async def test_network_errors_count_as_failures(client, auth, time_machine):
    await set_endpoint(client, auth)
    await paid(client, auth, time_machine)

    async def unreachable(url, headers, body):
        raise ConnectionError("connection refused")

    done = await worker.run_cycle(post_webhook=unreachable)
    assert done["webhooks_retrying"] == 2
    events = (await client.get("/v1/webhook-events", headers=auth)).json()
    assert events[0]["last_error"] == "ConnectionError"


async def test_merchants_only_see_their_own_events(client, auth, time_machine):
    await paid(client, auth, time_machine)
    other = (
        await client.post(
            "/v1/admin/merchants",
            json={"name": "Mwila Foods", "email": "mwila@example.com"},
            headers={"Authorization": "Bearer dev-admin-token"},
        )
    ).json()
    their_auth = {"Authorization": f"Bearer {other['api_key']}"}

    assert (await client.get("/v1/webhook-events", headers=their_auth)).json() == []
    mine = (await client.get("/v1/webhook-events", headers=auth)).json()
    resend = await client.post(f"/v1/webhook-events/{mine[0]['id']}/resend", headers=their_auth)
    assert resend.status_code == 404
