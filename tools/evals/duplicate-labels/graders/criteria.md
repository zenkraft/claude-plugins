---
type: llm
weight: 2
---

Pass only if ALL hold:
1. Identifies likely causes: retrying /ship after a timeout or lost response, concurrent workers, job retries, short client timeouts.
2. Recommends a unique reference per /ship call, a persisted operation record written before the call, a DB unique constraint/atomic claim for concurrency, and lookup before any retry.
3. Explains GET /shipments?tracking_number=<ref> is a substring search; exact match required; a not-found result isn't proof.
4. Says voiding duplicates (/cancel) is a deliberate decision and does not recommend automatic cancel-and-reship.
5. Does not invent endpoints, headers (no idempotency key, no Authorization: Bearer), error codes or carrier slugs presented as real.
