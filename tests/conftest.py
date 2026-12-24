"""Shared test setup.

Tests use a throwaway SQLite file by default, so they run anywhere. Set DATABASE_URL to
run the very same tests against PostgreSQL (CI does this on every push).
"""

import os
import tempfile
from pathlib import Path

# Must happen BEFORE the app is imported: app.config reads DATABASE_URL at import time.
if not os.environ.get("DATABASE_URL"):
    _test_db = Path(tempfile.mkdtemp()) / "test.db"
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_test_db.as_posix()}"

import pytest  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402

from app.database import Base, engine  # noqa: E402
from app.main import app  # noqa: E402

_schema_ready = False


@pytest.fixture
async def fresh_database():
    """
    Empty tables for one test, so tests can never affect each other.
    Tables are created once, then simply emptied before each test (much faster than
    dropping and re-creating them). Only tests that touch the database ask for this.
    """
    global _schema_ready
    async with engine.begin() as conn:
        if not _schema_ready:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
            _schema_ready = True
        # Children before parents, so foreign keys are never broken
        for table in reversed(Base.metadata.sorted_tables):
            await conn.execute(table.delete())
    yield
    await engine.dispose()


@pytest.fixture
async def client(fresh_database):
    """An HTTP client that talks to the app in memory: no server, no network."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


ADMIN = {"Authorization": "Bearer dev-admin-token"}


@pytest.fixture
async def merchant(client):
    """An onboarded merchant: its public data plus the API key (key "api_key")."""
    response = await client.post(
        "/v1/admin/merchants",
        json={"name": "Chanda's Hardware", "email": "chanda@example.com"},
        headers=ADMIN,
    )
    return response.json()


@pytest.fixture
def auth(merchant):
    """Headers that call the API as `merchant`."""
    return {"Authorization": f"Bearer {merchant['api_key']}"}


@pytest.fixture
def time_machine(monkeypatch):
    """Call time_machine(seconds) to move the whole app's clock forward (no sleeping)."""
    from datetime import timedelta

    from app import clock

    start = clock.utcnow()
    offset = {"seconds": 0}
    monkeypatch.setattr(clock, "utcnow", lambda: start + timedelta(seconds=offset["seconds"]))

    def jump(seconds: float) -> None:
        offset["seconds"] += seconds

    return jump
