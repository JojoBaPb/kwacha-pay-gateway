# 2. Append-Only Double-Entry Ledger

**Status:** Accepted (stage 3)

## Context

A `balance` column can be changed by any bug, and afterwards nobody can say why it has the value it has.

## Decision

- Every money movement is a journal entry with postings that sum to 0.
- Entries are never updated or deleted (an ORM guard refuses it). Mistakes are fixed with a new entry.
- `(kind, reference)` is unique, so the same event can't be booked twice.
- A balance is the sum of an account's postings.

## Consequences

- Every kwacha can be traced; `trial_balance() == 0` is a check we can run any time.
- More tables and queries than a single column. Fine at this scale; a busy system would add balance snapshots.
