---
type: llm
weight: 2
---

Pass only if ALL hold:
1. States header X-Zenkraft-Hmac-SHA256 = base64(HMAC-SHA256(key = Zenkraft API key, raw request body)).
2. Verifies over the raw body bytes before JSON parsing, with a constant-time comparison that cannot throw on malformed headers.
3. Says to persist the event before returning 200 (within 5 s) and to dedupe, since delivery is at least once.
4. Does not claim HMAC prevents replay attacks and does not invent an event-id or timestamp header.
5. Does not invent endpoints, headers (no idempotency key, no Authorization: Bearer), error codes or carrier slugs presented as real.
