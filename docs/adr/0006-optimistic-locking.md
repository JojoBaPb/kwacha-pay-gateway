# 6. Optimistic Locking for Payments and Refunds

**Status:** Accepted (stage 13)

## Context

Ten identical retries each start a background "submit" for the same payment. On PostgreSQL `SELECT ... FOR UPDATE SKIP LOCKED` makes them take turns, but SQLite ignores `FOR UPDATE`, and the tests run on both. A test failed about 1 run in 5: two submits both saw `created` and both called the provider.

## Decision

- `payments` and `refunds` get a `version` column (SQLAlchemy `version_id_col`).
- Every UPDATE adds `WHERE version = <the version I read>`. If another worker got there first, SQLAlchemy raises `StaleDataError`; we roll back and do nothing, because the winner already did the work.
- Providers are called with our own reference, so a duplicate call is "already received" (MTN answers 409).
- Keep `FOR UPDATE SKIP LOCKED` on PostgreSQL as well: fewer wasted provider calls.

## Consequences

- Correct on both databases, with no long-held locks.
- Losers of a race make one wasted provider call, which is harmless because of the shared reference.
