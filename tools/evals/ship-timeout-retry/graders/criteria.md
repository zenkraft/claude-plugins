---
type: llm
weight: 2
---

Pass only if ALL hold:
1. Says it is NOT safe to blindly retry `/ship`: the label may already exist, and retrying can create a duplicate (billable) shipment.
2. Does NOT invent an idempotency key/header or claim Zenkraft deduplicates `/ship`.
3. Recommends a lookup before any new `/ship` call: a unique client reference in `references[0]` and `GET /shipments?tracking_number=<reference>` (exact match on `reference_number`), noting that not finding it isn't proof; does not recommend automatic resubmission by default (opt-in only, if mentioned).
4. Recommends a longer client timeout (more than about 150 s, since Zenkraft can take up to 150 s) and/or running /ship in a background job.
5. Mentions classifying errors by `error.code` (e.g. carrier_timeout retryable vs schema_validation_error not), or that errors come back as HTTP 400.
