from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import settings
from app.database import engine
from app.metrics import router as metrics_router
from app.observability import observe_requests, setup_logging
from app.observability import router as status_router
from app.routes import admin, merchant, payments, providers, webhooks

setup_logging()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Startup
    settings.check_safe()  # Tables come from migrations (alembic upgrade head), not here
    yield
    # Shutdown
    await engine.dispose()


app = FastAPI(
    title="Kwacha Pay Gateway",
    description=(
        "Mobile-money payment gateway for Zambian merchants. "
        "SANDBOX ONLY: it talks to a built-in provider simulator and moves no real money."
    ),
    version="0.1.0",
    lifespan=lifespan,
)

app.middleware("http")(observe_requests)
app.include_router(status_router)
app.include_router(metrics_router)
app.include_router(admin.router)
app.include_router(merchant.router)
app.include_router(payments.router)
app.include_router(payments.refund_router)
app.include_router(providers.router)
app.include_router(webhooks.router)


@app.get("/", tags=["status"])
async def root():
    return {"name": "Kwacha Pay Gateway", "mode": "sandbox", "docs": "/docs"}
