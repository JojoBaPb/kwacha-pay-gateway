# 3. Idempotency Keys on Every POST

**Status:** Accepted (stage 6)

## Context

A merchant's request can time out after we created the payment. If they retry, a naive API creates a second payment and the customer is asked to pay twice.

## Decision

Same approach as Stripe and the IETF `Idempotency-Key` draft:

- `POST /v1/payments` and `POST /v1/payments/{payment_id}/refunds` need an `Idempotency-Key` header.
- Same key + same body: replay the first response (`Idempotent-Replayed: true`).
- Same key + different body: `422`. Same key still being processed: `409`.
- The key is claimed in its own transaction; the saved response is committed together with the payment.
- A key stuck "in progress" for 60 seconds (crashed server) can be taken over. Keys expire after 24 hours.

## Consequences

- Retries are always safe. The load test checks that a retry never creates a second payment.
- One extra table and one extra write per request.
