---
type: llm
weight: 2
---

Pass only if ALL hold:
1. Explains it means a carrier field is required because of another field's value (a meta dependency), and that the message names both fields.
2. Points to the carrier meta (custom_fields / billing_fields / customs, `dependency`, `node`) to find the field and where it goes in the body.
3. Says it is a fix-the-request error: retrying unchanged won't help.
4. Asks for or uses the actual error message/request rather than guessing a specific field name.
5. Does not invent endpoints, headers (no idempotency key, no Authorization: Bearer), error codes or carrier slugs presented as real.
