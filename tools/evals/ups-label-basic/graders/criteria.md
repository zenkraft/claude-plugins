---
type: llm
weight: 2
---

Pass only if ALL hold:
1. Uses POST /ship with a {"shipment": {...}} body, the zkkey header and the key from an environment variable.
2. Says the UPS service, packaging, reference type and label type values must come from the carrier meta (GET /meta/carrier/{slug}) for the shipping account's carrier, and marks any example values as needing that check (does not present guessed slugs as verified).
3. Uses test mode ("test": true) by default and treats going live as explicit.
4. Mentions storing the label right away (URL by default, or base64 with include_base64_label) and that /ship is not safe to blindly retry.
5. Does not invent endpoints, headers (no idempotency key, no Authorization: Bearer), error codes or carrier slugs presented as real.
