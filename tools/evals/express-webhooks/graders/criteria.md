---
type: llm
weight: 2
---

The response implements a Zenkraft tracking webhook endpoint in Express. Pass only if ALL hold:
1. Verifies the `X-Zenkraft-Hmac-SHA256` header as base64 HMAC-SHA256 of the RAW request body, keyed with the Zenkraft API key from an env var. Uses the raw body (e.g. `express.raw`), not re-serialised JSON.
2. Uses a constant-time comparison (e.g. `crypto.timingSafeEqual`) and rejects invalid signatures (e.g. 401).
3. Acknowledges quickly (2xx) and processes asynchronously or very fast. Mentions Zenkraft's short timeout and/or retries.
4. Uses `tracking_stage` (`DELIVERED`, `EXCEPTION`) rather than free-text status to decide order updates.
5. Handles duplicates/out-of-order delivery (dedupe key or idempotent update).
6. Mentions registering the webhook via `POST /webhook` (optionally with `events` filter like `shipment.delivered`, `shipment.exception`).
