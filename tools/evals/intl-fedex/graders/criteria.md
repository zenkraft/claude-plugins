---
type: llm
weight: 2
---

Pass only if ALL hold:
1. Explains customs_items (description, quantity, value, weight) plus carrier-specific `customs` fields from the FedEx integration's meta, placed by their `node`.
2. Says to resolve the FedEx integration from the shipping account and read its meta rather than guessing field names or slugs.
3. Does not invent HS codes, tax IDs or customs field slugs as facts; separates API fields from legal requirements.
4. Mentions shipping_documents (e.g. commercial invoice) and/or paperless trade via PATCH /ship as carrier-dependent.
5. Does not invent endpoints, headers (no idempotency key, no Authorization: Bearer), error codes or carrier slugs presented as real.
