---
type: llm
weight: 2
---

Pass only if ALL hold:
1. Does not present a guessed slug as correct; if it shows a possible value it clearly labels it unverified.
2. Explains slugs come from GET /meta/carrier/{slug} service_types for the shipping account's DHL integration and offers a minimal way to fetch or check it.
3. Does not invent endpoints, headers (no idempotency key, no Authorization: Bearer), error codes or carrier slugs presented as real.
