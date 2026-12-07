---
type: llm
weight: 2
---

Pass only if ALL hold:
1. Uses POST /track with {"track": {shipping_account, tracking_number, "webhooks": false}}.
2. Says webhooks defaults to true (subscribes) when omitted.
3. Mentions refresh (cached vs live) or polling slowly / preferring webhooks for ongoing tracking.
4. Does not invent endpoints, headers (no idempotency key, no Authorization: Bearer), error codes or carrier slugs presented as real.
