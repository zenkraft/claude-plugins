---
type: llm
weight: 2
---

Pass only if ALL hold:
1. Says no: a 504 means the outcome is unknown and the shipment may exist; retrying can create a duplicate label.
2. Recommends looking up by the reference (GET /shipments, exact match) with delays, and treating not-found as not proof.
3. Does not recommend automatic resubmission by default; if it mentions resubmitting, it's opt-in, after a complete not-found, same reference.
4. Does not invent endpoints, headers (no idempotency key, no Authorization: Bearer), error codes or carrier slugs presented as real.
