# 4. Provider Callbacks Are Only Hints

**Status:** Accepted (stage 8)

## Context

MTN MoMo callbacks are not signed, can arrive by PUT or POST, can arrive twice, or not at all. Anyone who guesses the URL could send "SUCCESSFUL".

## Decision

- A callback never changes a payment by itself. It only makes us ask the provider: `GET /requesttopay/{reference}`.
- The worker also polls pending payments whose callback hasn't come, and expires them after MTN's 5-minute approval window.

## Consequences

- A forged callback does nothing; a lost one only delays the result.
- One extra request per payment to the provider.
