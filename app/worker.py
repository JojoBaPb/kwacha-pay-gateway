"""
Background worker:  python -m app.worker

Every few seconds it:
1. submits payments still in "created" (the provider was down, or the API restarted)
2. polls pending payments whose callback never came
3. (simulator mode) lets the simulated provider send its callbacks
4. submits and polls refunds
5. delivers webhooks to merchants (with retries)

Run as many copies as you like: each payment is locked while it's being worked on.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta

import httpx
from prometheus_client import start_http_server
from sqlalchemy import select

from app import clock, collection, metrics, models, payments, refunds, webhooks
from app.config import settings
from app.database import SessionLocal, engine
from app.observability import setup_logging
from app.providers import simulator

log = logging.getLogger(__name__)

POLL_AFTER = timedelta(seconds=10)  # Give the callback a chance before polling


async def _ids(model, status: str, older_than: timedelta, column) -> list[str]:
    """Public IDs of payments or refunds in `status` whose `column` is older than `older_than`."""
    cutoff = clock.utcnow() - older_than
    async with SessionLocal() as db:
        rows = await db.scalars(
            select(model.public_id)
            .where(model.status == status, column <= cutoff)
            .order_by(model.id)
            .limit(100)
        )
        return list(rows)


async def _payment_ids(status: str, older_than: timedelta, column) -> list[str]:
    return await _ids(models.Payment, status, older_than, column)


async def fail_unsubmittable(public_id: str) -> None:
    """A payment we couldn't even send within the approval window will never work."""
    async with SessionLocal() as db:
        payment = await collection._lock_payment(db, public_id)
        if payment is not None and payment.status == payments.CREATED:
            payments.transition(payment, payments.FAILED, "PROVIDER_UNAVAILABLE")
            await collection.commit_unless_stale(db, public_id)


async def run_cycle(
    post_callback: Callable[[str, dict], Awaitable[None]] | None = None,
    post_webhook: webhooks.Post | None = None,
) -> dict:
    """One round of work. Returns counters (handy for tests and logs)."""
    done = {"submitted": 0, "given_up": 0, "polled": 0, "callbacks": 0}

    # 1. Submit "created" payments (retry with the same provider_reference)
    for public_id in await _payment_ids(payments.CREATED, timedelta(0), models.Payment.created_at):
        await collection.submit_payment(public_id)
        done["submitted"] += 1
    for public_id in await _payment_ids(
        payments.CREATED, collection.APPROVAL_WINDOW, models.Payment.created_at
    ):
        await fail_unsubmittable(public_id)
        done["given_up"] += 1

    # 2. Poll pending payments (callbacks can be lost)
    for public_id in await _payment_ids(payments.PENDING, POLL_AFTER, models.Payment.submitted_at):
        await collection.refresh_payment(public_id)
        done["polled"] += 1

    # 3. Refunds: submit, give up on ones that can't be sent, poll the rest
    for public_id in await _ids(
        models.Refund, refunds.CREATED, timedelta(0), models.Refund.created_at
    ):
        await refunds.submit_refund(public_id)
    for public_id in await _ids(
        models.Refund, refunds.CREATED, collection.APPROVAL_WINDOW, models.Refund.created_at
    ):
        await refunds.fail_unsubmittable(public_id)
    for public_id in await _ids(
        models.Refund, refunds.PENDING, timedelta(0), models.Refund.submitted_at
    ):
        await refunds.refresh_refund(public_id)
        done["refunds_polled"] = done.get("refunds_polled", 0) + 1

    # 4. Simulated provider sends its callbacks
    if settings.provider_mode == "simulator" and post_callback is not None:
        done["callbacks"] = await simulator.send_due_callbacks(post_callback)

    # 5. Deliver webhooks to merchants
    if post_webhook is not None:
        for name, count in (await webhooks.deliver_due(post_webhook)).items():
            done[f"webhooks_{name}"] = count

    return done


async def main() -> None:
    setup_logging()
    log.info("Worker started (every %ss)", settings.worker_interval_seconds)
    if settings.worker_metrics_port:
        start_http_server(settings.worker_metrics_port, registry=metrics.worker_registry)

    async with httpx.AsyncClient(timeout=10) as http:

        async def post_callback(url: str, body: dict) -> None:
            await http.post(url, json=body)

        async def post_webhook(url: str, headers: dict, body: str) -> int:
            response = await http.post(url, headers=headers, content=body)
            return response.status_code

        try:
            while True:
                try:
                    done = await run_cycle(post_callback, post_webhook)
                    metrics.record_worker_cycle(ok=True)
                    if any(done.values()):
                        log.info("Worker cycle: %s", done)
                except Exception:
                    metrics.record_worker_cycle(ok=False)
                    log.exception("Worker cycle failed; trying again next cycle")
                await asyncio.sleep(settings.worker_interval_seconds)
        finally:
            await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
