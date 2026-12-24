# 🏗 Architecture

## The Big Picture

```mermaid
flowchart LR
    M[Merchant's shop] -- "REST + API key" --> API
    P[MTN MoMo / simulator] -- "callback (hint)" --> API
    subgraph Gateway
        API[API<br/>FastAPI, 3 pods]
        W[Worker<br/>2 pods]
        CJ[CronJobs<br/>reconcile, purge]
        DB[(PostgreSQL)]
    end
    API --> DB
    W --> DB
    CJ --> DB
    API -- "request to pay, GET status" --> P
    W -- "retry, poll, refunds" --> P
    W -- "signed webhooks" --> M
    PR[Prometheus] -. scrape .-> API
    PR -. scrape .-> W
```

- **API** answers merchants and provider callbacks. It keeps nothing in memory between requests, so any pod can answer anything.
- **Worker** does everything that must happen even if nobody calls the API: retrying submissions, polling lost callbacks, expiring old prompts, refunds and webhooks.
- **PostgreSQL** is the only source of truth. Every important change is one transaction.
- **CronJobs** run the nightly reconciliation and the retention purge.

## A Payment's Life

```mermaid
stateDiagram-v2
    [*] --> created: POST /v1/payments
    created --> pending: provider accepted the prompt
    created --> failed: provider refused / unreachable for 5 min
    pending --> succeeded: provider says SUCCESSFUL (+ ledger entry)
    pending --> failed: provider says FAILED
    pending --> expired: no answer after the approval window
    succeeded --> [*]
    failed --> [*]
    expired --> [*]
```

`app/payments.py: transition()` is the only place a status changes. It refuses moves that aren't on this diagram, records a `PaymentEvent`, and queues the webhook in the outbox, all in the same transaction.

## What Happens in One Transaction

When a payment succeeds, these are saved together or not at all:

1. `payments.status = succeeded` (version-checked: `WHERE version = <what I read>`)
2. A `payment_events` row (the audit trail)
3. A balanced journal entry: provider clearing ↑, merchant balance ↑, platform fees ↑
4. Any AML flags (`compliance_flags`)
5. The `payment.succeeded` webhook in `outbox_events`

If the process dies half way, nothing is saved and the next worker starts again. The chaos tests in `tests/test_operations.py` kill the worker at the two worst moments to prove it.

## Where Things Live

| Folder / file | What's in it |
|---|---|
| `app/money.py`, `app/phones.py` | Kwacha amounts and Zambian phone numbers (no database) |
| `app/ledger.py` | Double-entry bookkeeping |
| `app/payments.py`, `app/collection.py` | The state machine; submitting and confirming payments |
| `app/idempotency.py` | Idempotency keys |
| `app/providers/` | The provider interface, the simulator and the MTN adapter |
| `app/outbox.py`, `app/webhooks.py` | Webhook signing and delivery |
| `app/refunds.py`, `app/reconciliation.py`, `app/compliance.py` | Refunds, daily checks, limits and AML |
| `app/worker.py` | The background loop |
| `app/observability.py`, `app/metrics.py` | Logs, request IDs, health checks, Prometheus |
| `deploy/` | Kubernetes manifests and Prometheus config |
| `docs/adr/` | Why the big decisions were made |

## Running More Than One Copy

| Problem | What stops it |
|---|---|
| Two workers pick the same payment | `SELECT ... FOR UPDATE SKIP LOCKED` (PostgreSQL) + version check (everywhere) |
| A merchant retries a POST | Idempotency key: same key + same body = the first answer replayed |
| Two refunds spend the same balance | Hold account + `merchants.balance_version` compare-and-swap |
| The same ledger event booked twice | Unique `(kind, reference)` on journal entries |
| Three API pods migrate at once | Migrations run once in a Kubernetes Job, before the new pods start |
