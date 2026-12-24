import pytest

from app import observability
from app.config import Settings


async def test_root_says_sandbox(client):
    response = await client.get("/")
    assert response.status_code == 200
    assert response.json()["mode"] == "sandbox"


async def test_health(client):
    response = await client.get("/health")
    assert response.json() == {"status": "ok"}
    assert len(response.headers["x-request-id"]) == 32


async def test_ready_when_database_answers(client):
    response = await client.get("/ready")
    assert response.status_code == 200
    assert response.json()["checks"]["database"] == "ok"


async def test_not_ready_when_database_is_down(client, monkeypatch):
    async def down():
        raise OSError("connection refused")

    monkeypatch.setattr(observability, "check_database", down)
    response = await client.get("/ready")
    assert response.status_code == 503


async def test_dangerous_request_ids_are_replaced(client):
    forged = 'x\n{"level": "ERROR"}'
    response = await client.get("/health", headers={"X-Request-ID": forged})
    assert response.headers["x-request-id"] != forged


def test_production_refuses_sqlite():
    unsafe = Settings(environment="production", database_url="sqlite+aiosqlite:///x.db")
    with pytest.raises(RuntimeError):
        unsafe.check_safe()
