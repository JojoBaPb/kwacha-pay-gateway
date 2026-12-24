# 1. Money as Integer Ngwee

**Status:** Accepted (stage 2)

## Context

`0.1 + 0.2` is `0.30000000000000004` in Python. A payment system that adds floats will slowly lose or invent ngwee, and the ledger will stop balancing.

## Decision

- Every amount is an `int` of ngwee (K1 = 100 ngwee), wrapped in a `Money` type that refuses floats.
- Fees are basis points (250 = 2.5%) with one rounding rule: round half up, `(amount * bp + 5000) // 10000`.
- Kwacha with decimals only appear at the edges (display, `to_kwacha()`).

## Consequences

- Sums are exact, the trial balance is exactly 0.
- The API takes and returns ngwee (`"amount": 10000` is K100.00), which needs to be clear in the docs.
