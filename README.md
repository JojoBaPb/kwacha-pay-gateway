<h1 align="center">Kwacha Pay Gateway</h1>

<p align="center">
A mobile-money payment gateway for Zambian merchants, built with FastAPI and PostgreSQL.<br>
<b>Sandbox only:</b> it talks to a built-in provider simulator and moves no real money.
</p>

<p align="center">
<a href="https://github.com/JojoBaPb/kwacha-pay-gateway/actions/workflows/ci.yml"><img src="https://github.com/JojoBaPb/kwacha-pay-gateway/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
</p>

---

## Key Features

- **Kwacha done right** – Every amount is whole ngwee (integers), never floats. Fees use basis points with one documented rounding rule.
- **Zambian numbers** – Accepts any common way of typing a mobile number and knows the ZICTA prefix plan (MTN, Airtel, Zamtel, Beeline).
- **Double-entry ledger** – Every money movement is a balanced journal entry. Entries are append-only and can never be booked twice.
- **Payment state machine** – `created → pending → succeeded / failed / expired`. One function is the only way to change a status, and every change is recorded as an event.
- **Idempotency keys** – Creating a payment or a refund needs an `Idempotency-Key`. Retries replay the first answer, so a dropped connection can never charge a customer twice.
- **Verify, don't trust** – MTN callbacks aren't signed, so a callback only triggers a status check with the provider. A forged "SUCCESSFUL" callback changes nothing.
- **Safe under concurrency** – Rows are locked on PostgreSQL and every status change is version-checked, so two workers (or ten retries) can't both finish the same payment. Tested with a "kill the worker mid-payment" chaos test.
- **Signed webhooks via a transactional outbox** – Events are saved in the same transaction as the change, signed with the Standard Webhooks scheme, retried with backoff for ~2 days, then dead-lettered and resendable. Webhook URLs are checked against SSRF.
- **Refunds with a hold** – Full or partial refunds. The amount moves to a hold account first, so two refunds can never spend the same balance. Our fee is kept, like Stripe.
- **Daily reconciliation** – Matches our records against the provider's statement and records every break (missing on either side, late success, amount mismatch) for a person to resolve.
- **Safeguarding and settlement checks** – Money held at providers must cover everything owed to merchants; balances not settled within 2 business days are flagged.
- **Compliance built in** – Customer and merchant daily limits, AML flags (large transactions and possible structuring) that only the operator sees, encrypted phone numbers, 10-year retention, data-subject requests and an append-only audit log.
- **Observable** – Request IDs, JSON logs, `/health` + `/ready`, Prometheus metrics (payment funnel, stuck payments, dead webhooks) and alert rules.
- **Deployable** – Docker Compose for local runs; Kubernetes manifests with a migration Job, probes, a scalable worker and nightly CronJobs.
- **Provider simulator + MTN MoMo adapter** – A simulator that behaves like MTN's sandbox (approvals, rejections, timeouts, missing and duplicate callbacks), plus an MTN Collections adapter tested against a fake MTN.

## How a Payment Flows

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
    G->>G: succeeded + ledger entry + AML check (one transaction)
    G-->>M: signed webhook (from the outbox)
    W->>P: polls payments whose callback never came
```

More detail: [docs/architecture.md](docs/architecture.md) and the decision records in [docs/adr](docs/adr).

## Regulatory Notes

What the Zambian rules say, and where the code deals with it. Figures change: check the current versions before any real use.

| Rule | Source | In the code |
|---|---|---|
| Customer funds are safeguarded: held ≥ owed | BoZ E-Money Directives 2023 (19–21) | `app/reconciliation.py` safeguarding check |
| Merchants are settled within 2 business days | E-Money Directive 31 | Settlement check (weekends + public holidays skipped) |
| Tier 1 wallet limit: K20,000 per day | BoZ Circular 01/2020 | `app/compliance.py` customer daily limit |
| Report transactions ≥ USD 10,000 equivalent within 3 working days | FIC (Prescribed Threshold) Regulations, SI 53/2022 | `large_transaction` flag with a review date |
| No tipping off | Financial Intelligence Centre Act | Flags are only visible to the operator |
| Keep records for 10 years | FIC General Regulations SI 54/2022, Directive 40 | Retention; phone erased after 10 years, money record kept |
| Protect personal data; answer access and erasure requests | Data Protection Act No. 3 of 2021 | Encrypted phone numbers, data-subject endpoints, audit log |
| Payment systems need a BoZ licence | National Payment Systems Act | Why this project is **sandbox only** |

## Test Phone Numbers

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

## Quick Start (Docker)

```bash
docker compose up --build
```

Starts PostgreSQL, the API and the worker. Add Prometheus with `docker compose --profile monitoring up`.

API: http://localhost:8000 · Interactive docs: http://localhost:8000/docs · Prometheus: http://localhost:9090

## Manual Installation

```bash
python -m venv venv
# Windows:            venv\Scripts\activate
# Linux/macOS/Termux: source venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env          # optional: the defaults use a local SQLite file
alembic upgrade head
uvicorn app.main:app --reload
python -m app.worker          # in a second terminal
```

## Tests

```bash
pytest
pytest --cov=app --cov-report=term-missing
k6 run loadtest/payments.js   # load test against a running stack (p95 < 500 ms, no double charges)
```

CI runs the linter and the full test suite on SQLite **and** PostgreSQL for every push.

### Load Test Benchmark (Docker Compose + PostgreSQL 16)

Verified `k6 run loadtest/payments.js` results:

- **Test Suite:** 204 passing tests (pytest, including concurrency and worker-kill chaos tests; CI runs on SQLite and PostgreSQL 16).
- **Load Profile:** 3,429 total HTTP requests (2,849 iterations) ramping to 50 iterations/s with 20% idempotency-key retries.
- **Latency (POST /v1/payments):** p50 17.80 ms, p95 110.57 ms (threshold < 500 ms), max 332.63 ms.
- **Reliability:** 0.00% error rate (0 / 3,429 failed) and 0 double charges.

## Deploying

```bash
kubectl apply -f deploy/k8s/config.yaml
kubectl -n kwacha-pay create secret generic kwacha-pay-secrets ...   # see secret.example.yaml
kubectl apply -f deploy/k8s/migrate-job.yaml                          # migrations, once per release
kubectl apply -k deploy/k8s
```

The app refuses to start in production with SQLite or any development secret.

## Design Trade-offs

- **I poll as well as listen for callbacks.** MTN callbacks can be lost or duplicated, and they aren't signed. Polling costs a few extra requests, but no payment is ever stuck because one HTTP call went missing.
- **I chose a ledger over a `balance` column.** It's more tables and more code, but every kwacha can be traced to the entry that moved it, and the trial balance proves nothing was lost.
- **I used optimistic locking instead of only `SELECT ... FOR UPDATE`.** Row locks work on PostgreSQL, but SQLite ignores them, and my tests run on both. A version check works everywhere: the loser of a race rolls back and does nothing. Found the hard way: a test that failed 1 run in 5.
- **Webhooks go through an outbox, not straight from the request.** Sending inside the request would mean a crash could save the payment without telling the merchant, or tell the merchant about a payment that was rolled back.
- **The simulator is part of the app.** Without a licence I can't touch real money, so the simulator lets anyone run every failure case (no funds, timeouts, duplicate callbacks) in seconds.
- **What I'd do next:** Airtel Money adapter, settlement payouts (disbursements), a merchant dashboard, and moving encryption keys into a KMS.

## Tech Stack

| Component | Technology |
|---|---|
| Framework | FastAPI |
| Database | PostgreSQL 16 (SQLite for local development) |
| ORM / Migrations | SQLAlchemy 2.1 (async) / Alembic |
| Validation | Pydantic v2 |
| Observability | Structured JSON logs, Prometheus |
| Containerization | Docker / Docker Compose / Kubernetes |
| Testing | pytest, k6 |
| CI | GitHub Actions |

## License

MIT – see [LICENSE](LICENSE).
