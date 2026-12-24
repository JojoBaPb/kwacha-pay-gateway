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
- ✅ **Verify, don't trust** – MTN callbacks aren't signed, so a callback only triggers a status check with the provider. A forged "SUCCESSFUL" callback changes nothing.
- 🔍 **Daily reconciliation** – Matches our records against the provider's statement and records every break (missing on either side, late success, amount mismatch) for a person to resolve.
- 🛡 **Safeguarding and settlement checks** – Money held at providers must cover everything owed to merchants, and merchant balances are flagged if not settled within 2 business days (weekends and Zambian public holidays skipped).
- ↩️ **Refunds with a hold** – Full or partial refunds. The amount moves to a hold account first, so two refunds can never spend the same balance (plus optimistic locking for the race). Our fee is kept, like Stripe.
- 📬 **Signed webhooks via a transactional outbox** – Events are saved in the same transaction as the change, signed with the Standard Webhooks scheme (`webhook-id`, `webhook-timestamp`, `webhook-signature`), retried with backoff for ~2 days, then dead-lettered and resendable. Webhook URLs are checked against SSRF.
- ⏱ **Worker** – Retries submissions when a provider is down, polls payments whose callback got lost, and expires prompts after MTN's 5-minute approval window.
- 📲 **Provider simulator + MTN MoMo adapter** – A built-in simulator that behaves like MTN's sandbox (approvals, rejections, timeouts, missing and duplicate callbacks), plus an MTN Collections adapter tested against a fake MTN.
- 🔁 **Idempotency keys** – Creating a payment or a refund needs an `Idempotency-Key`. Retries replay the first answer, so a dropped connection can never charge a customer twice.
- 🧾 **Fee disclosure** – The fee is quoted and returned the moment a payment is created.
- 🔑 **Merchant API keys** – Keys are shown once and stored only as HMAC-SHA256 fingerprints. Revoke a key instantly or suspend a merchant.

## 🔄 How a Payment Flows

```mermaid
sequenceDiagram
    participant M as Merchant
    participant G as Gateway API
    participant W as Worker
    participant P as MTN / Airtel
    participant C as Customer's phone
    M->>G: POST /v1/payments (Idempotency-Key)
    G-->>M: 201 created (fee shown)
    G->>P: request to pay (our reference)
    P->>C: "Approve K100 to Chanda's Hardware?"
    C->>P: approves with PIN
    P->>G: callback (unsigned, just a hint)
    G->>P: GET status (the real answer)
    G->>G: succeeded + ledger entry (one transaction)
    W->>P: polls payments whose callback never came
```

## 🧪 Test Phone Numbers

The simulator decides what happens from the **last 4 digits** of the customer's number (any prefix: 096, 097, 095...):

| Ends in | What happens |
|---|---|
| `0002` | Fails: `NOT_ENOUGH_FUNDS` |
| `0003` | Customer rejects the prompt: `APPROVAL_REJECTED` |
| `0004` | Customer never answers: fails after the 5-minute approval window |
| `0005` | Succeeds, but the callback never arrives (the gateway must poll) |
| `0006` | Succeeds, and the callback arrives twice (the gateway must de-duplicate) |
| `0007` | Provider is down (`503`) |
| `0008` | Fails: `PAYER_NOT_FOUND` |
| `0009` | Payment succeeds, but refunds to it fail: `PAYEE_NOT_ALLOWED_TO_RECEIVE` |
| anything else | Succeeds after a few seconds |

## 📦 Quick Start (Docker)

```bash
docker compose up --build
```

Starts PostgreSQL, the API and the worker. Without Docker, run the worker in a second terminal:
`python -m app.worker`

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
