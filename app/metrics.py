"""
Prometheus metrics: how busy the API is, how fast it answers, and where payments are stuck.

Two kinds of numbers:
- Counted as they happen, inside this process: requests and how long they took.
- Counted from the database when Prometheus asks (GET /metrics): payments by status,
  webhooks waiting, open compliance flags. The database is the truth, so these stay
  right after a restart and with several API copies running.

The worker is a separate process, so it has its own small registry and its own port.
"""

import time

from fastapi import APIRouter, Depends, HTTPException, Response, Security, status
from fastapi.security import HTTPAuthorizationCredentials
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from sqlalchemy import func, select

from app import clock, models, payments, security
from app.auth import bearer
from app.clock import as_utc
from app.config import settings
from app.database import SessionLocal

# Our own registries instead of the global default one: no surprise metrics from
# libraries, and the API and the worker each export only what they actually measure.
api_registry = CollectorRegistry()
worker_registry = CollectorRegistry()

# -------------------------------
# API metrics (counted as they happen)
# -------------------------------
REQUESTS = Counter(
    "kwacha_http_requests_total",
    "HTTP requests answered",
    ["method", "route", "status"],  # route = "/v1/payments/{payment_id}", never the real ID
    registry=api_registry,
)
LATENCY = Histogram(
    "kwacha_http_request_duration_seconds",
    "How long requests took",
    ["method", "route"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
    registry=api_registry,
)

# -------------------------------
# Business metrics (read from the database on every scrape)
# -------------------------------
PAYMENTS = Gauge("kwacha_payments", "Payments by status", ["status"], registry=api_registry)
OLDEST_PENDING = Gauge(
    "kwacha_oldest_pending_payment_seconds",
    "Age of the oldest payment still waiting for the customer (0 if none)",
    registry=api_registry,
)
WEBHOOK_EVENTS = Gauge(
    "kwacha_webhook_events", "Webhook events by delivery status", ["status"], registry=api_registry
)
OPEN_FLAGS = Gauge(
    "kwacha_open_compliance_flags", "AML flags waiting for review", registry=api_registry
)
OPEN_BREAKS = Gauge(
    "kwacha_open_reconciliation_breaks",
    "Differences with the provider not resolved yet",
    registry=api_registry,
)

PAYMENT_STATUSES = (
    payments.CREATED,
    payments.PENDING,
    payments.SUCCEEDED,
    payments.FAILED,
    payments.EXPIRED,
)
WEBHOOK_STATUSES = ("pending", "delivered", "failed", "no_endpoint")

# -------------------------------
# Worker metrics (exported by the worker on its own port)
# -------------------------------
WORKER_CYCLES = Counter(
    "kwacha_worker_cycles_total", "Worker rounds", ["result"], registry=worker_registry
)
WORKER_LAST_SUCCESS = Gauge(
    "kwacha_worker_last_success_timestamp_seconds",
    "When the worker last finished a round without crashing (alert if it gets old)",
    registry=worker_registry,
)


def record_request(method: str, route: str, status_code: int, seconds: float) -> None:
    """Called by the logging middleware once per request."""
    REQUESTS.labels(method, route, str(status_code)).inc()
    LATENCY.labels(method, route).observe(seconds)


def record_worker_cycle(ok: bool) -> None:
    WORKER_CYCLES.labels("ok" if ok else "error").inc()
    if ok:
        WORKER_LAST_SUCCESS.set(time.time())


async def refresh_business_metrics() -> None:
    """Re-counts everything from the database (a few quick GROUP BY queries)."""
    async with SessionLocal() as db:
        # 1. Payments by status (every status shows up, even with 0, so graphs don't break)
        counts = dict(
            (
                await db.execute(
                    select(models.Payment.status, func.count()).group_by(models.Payment.status)
                )
            ).all()
        )
        for name in PAYMENT_STATUSES:
            PAYMENTS.labels(name).set(counts.get(name, 0))

        # 2. The oldest payment still waiting: if this keeps growing, polling is broken
        oldest = await db.scalar(
            select(func.min(models.Payment.submitted_at)).where(
                models.Payment.status == payments.PENDING
            )
        )
        age = (clock.utcnow() - as_utc(oldest)).total_seconds() if oldest else 0
        OLDEST_PENDING.set(max(age, 0))

        # 3. Webhooks
        counts = dict(
            (
                await db.execute(
                    select(models.OutboxEvent.status, func.count()).group_by(
                        models.OutboxEvent.status
                    )
                )
            ).all()
        )
        for name in WEBHOOK_STATUSES:
            WEBHOOK_EVENTS.labels(name).set(counts.get(name, 0))

        # 4. Things a person has to look at
        OPEN_FLAGS.set(
            await db.scalar(
                select(func.count())
                .select_from(models.ComplianceFlag)
                .where(models.ComplianceFlag.status == "open")
            )
        )
        OPEN_BREAKS.set(
            await db.scalar(
                select(func.count())
                .select_from(models.ReconciliationBreak)
                .where(models.ReconciliationBreak.resolved.is_(False))
            )
        )


# -------------------------------
# GET /metrics
# -------------------------------
router = APIRouter(tags=["status"])


async def require_metrics_token(
    credentials: HTTPAuthorizationCredentials | None = Security(bearer),
) -> None:
    """Payment counts are business data: only Prometheus (with its token) may read them."""
    if credentials is None or not security.tokens_match(
        credentials.credentials, settings.metrics_token
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Metrics token required")


@router.get("/metrics", include_in_schema=False, dependencies=[Depends(require_metrics_token)])
async def metrics() -> Response:
    await refresh_business_metrics()
    return Response(generate_latest(api_registry), media_type=CONTENT_TYPE_LATEST)
