# 5. Webhooks Through a Transactional Outbox

**Status:** Accepted (stage 9)

## Context

If we send the webhook inside the request and then the database commit fails, the merchant was told about a payment that doesn't exist. If we commit first and crash before sending, the merchant is never told.

## Decision

- `transition()` adds an `outbox_events` row in the same transaction as the status change.
- The worker delivers outbox rows later, signed with Standard Webhooks (`webhook-id`, `webhook-timestamp`, `webhook-signature`).
- Retries with backoff and jitter for about 2 days, then the event is dead-lettered and can be resent by an admin.

## Consequences

- "Saved" and "will be announced" can never disagree.
- Delivery is at-least-once: merchants must de-duplicate with `webhook-id` (the docs say so).
