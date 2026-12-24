<h1 align="center">💸 Kwacha Pay Gateway</h1>

<p align="center">
A mobile-money payment gateway for Zambian merchants, built with FastAPI and PostgreSQL.<br>
<b>Sandbox only:</b> it talks to a built-in provider simulator and moves no real money.
</p>

---

> 🚧 Work in progress: this README grows with every stage of the build.

## ✨ Key Features

- 💰 **Kwacha done right** – Every amount is whole ngwee (integers), never floats. Fees use basis points with one documented rounding rule.
- 📱 **Zambian numbers** – Accepts any common way of typing a mobile number and knows the ZICTA prefix plan (MTN, Airtel, Zamtel, Beeline).
- 📒 **Double-entry ledger** – Every money movement is a balanced journal entry. Entries are append-only and can never be booked twice.
- 🚦 **Payment state machine** – `created → pending → succeeded / failed / expired`. One function is the only way to change a status, and every change is recorded as an event.
- 🔁 **Idempotency keys** – Creating a payment needs an `Idempotency-Key`. Retries replay the first answer, so a dropped connection can never charge a customer twice.
- 🧾 **Fee disclosure** – The fee is quoted and returned the moment a payment is created.
- 🔑 **Merchant API keys** – Keys are shown once and stored only as HMAC-SHA256 fingerprints. Revoke a key instantly or suspend a merchant.

## 📦 Quick Start (Docker)

```bash
docker compose up --build
```

API: http://localhost:8000 · Interactive docs: http://localhost:8000/docs

## ⚙️ Manual Installation

```bash
python -m venv venv
# Windows:            venv\Scripts\activate
# Linux/macOS/Termux: source venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env          # optional: the defaults use a local SQLite file
alembic upgrade head
uvicorn app.main:app --reload
```

## 🧪 Tests

```bash
pytest
pytest --cov=app --cov-report=term-missing
```

CI runs the linter and the full test suite on SQLite **and** PostgreSQL for every push.

## 🛠 Tech Stack

| Component | Technology |
|---|---|
| Framework | FastAPI |
| Database | PostgreSQL 16 (SQLite for local development) |
| ORM / Migrations | SQLAlchemy 2.0 (async) / Alembic |
| Validation | Pydantic v2 |
| Containerization | Docker / Docker Compose |
| CI | GitHub Actions |
