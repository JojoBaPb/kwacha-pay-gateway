import contextvars
import json
import logging
import re
import time
import uuid

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import text

from app import metrics
from app.config import settings
from app.database import engine

log = logging.getLogger("app.requests")

# -------------------------------
# Request IDs
# -------------------------------
# One value per request (a ContextVar is a "global variable per request")
request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")

# Only short, simple IDs are accepted from callers (blocks log injection)
SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def pick_request_id(header_value: str | None) -> str:
    """Keeps the caller's request ID if it is safe, otherwise generates a new one."""
    if header_value and SAFE_REQUEST_ID.fullmatch(header_value):
        return header_value
    return uuid.uuid4().hex


# -------------------------------
# Logging
# -------------------------------
class JsonFormatter(logging.Formatter):
    """Writes each log record as one line of JSON."""

    EXTRA_FIELDS = ("method", "route", "status", "duration_ms", "payment_id", "merchant_id")

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": request_id_var.get(),
        }
        for field in self.EXTRA_FIELDS:
            if hasattr(record, field):
                entry[field] = getattr(record, field)
        if record.exc_info:
            entry["error"] = self.formatException(record.exc_info)
        return json.dumps(entry)


class TextFormatter(logging.Formatter):
    """Readable log lines for the terminal."""

    def format(self, record: logging.LogRecord) -> str:
        record.request_id = request_id_var.get()
        return super().format(record)


def setup_logging() -> None:
    """Configures the root logger (JSON in Docker, plain text locally)."""
    handler = logging.StreamHandler()
    if settings.log_json:
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(
            TextFormatter("%(asctime)s %(levelname)-7s [%(request_id)s] %(name)s: %(message)s")
        )
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(settings.log_level.upper())


# -------------------------------
# Middleware
# -------------------------------
async def observe_requests(request: Request, call_next):
    """Gives every request an ID, times it and writes one log line."""
    # 1. Pick the request ID
    request_id = pick_request_id(request.headers.get("x-request-id"))
    token = request_id_var.set(request_id)
    start = time.perf_counter()
    status_code = 500  # What the user gets if the route crashes

    # 2. Run the actual route
    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers["X-Request-ID"] = request_id
        return response

    # 3. Always log, even on errors
    finally:
        route = getattr(request.scope.get("route"), "path", "unmatched")
        seconds = time.perf_counter() - start
        duration_ms = round(seconds * 1000, 2)
        metrics.record_request(request.method, route, status_code, seconds)
        log.info(
            "%s %s -> %s",
            request.method,
            route,
            status_code,
            extra={
                "method": request.method,
                "route": route,
                "status": status_code,
                "duration_ms": duration_ms,
            },
        )
        request_id_var.reset(token)


# -------------------------------
# Health checks
# -------------------------------
router = APIRouter(tags=["status"])


@router.get("/health")
async def health():
    """Liveness: answers as long as the process is running."""
    return {"status": "ok"}


async def check_database() -> None:
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))


@router.get("/ready")
async def ready(response: Response):
    """Readiness: checks that the database answers before taking traffic."""
    checks: dict[str, str] = {}
    try:
        await check_database()
        checks["database"] = "ok"
    except Exception as exc:  # noqa: BLE001 (any failure means "not ready")
        checks["database"] = f"error: {type(exc).__name__}"

    is_ready = all(value == "ok" for value in checks.values())
    if not is_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ready" if is_ready else "not ready", "checks": checks}
