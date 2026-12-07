---
type: llm
weight: 2
---

The response is Django code (or a clear plan plus code) for creating UPS labels through Zenkraft. Pass only if ALL hold:
1. Authenticates with the `zkkey` HTTP header and reads the key from an environment variable (ZENKRAFT_API_KEY or Django settings populated from env). No hardcoded key, no `Authorization: Bearer`.
2. Uses a production host `https://api.zenkraft.com` (or the EU host) and `"test": true` for testing. Does NOT use any other zenkraft.com host or invent a separate sandbox host.
3. Sends `POST /ship` with a body wrapped in `{"shipment": {...}}` that includes `shipping_account`, sender/recipient, packages, uppercase `KG`/`CM` units (or explicitly converts), and a `service` slug.
4. Does not hardcode guessed UPS service slugs as if they were certain. It either reads them from the meta API (`/meta/carrier/ups_rest` or similar) or from `/rate` results, or clearly tells the user to take them from meta/rate.
5. Treats `/ship` as non-idempotent: no blind automatic retry. It either uses a unique reference with a lookup before retrying, or explicitly warns against retrying without checking.
6. Saves the label from `packages[].label` (base64 decode or URL download).
