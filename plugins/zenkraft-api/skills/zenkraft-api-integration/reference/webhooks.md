# Tracking webhooks

Zenkraft watches your shipments' tracking and POSTs updates to your callback URL. That replaces polling `/track`.

## Contents
- Which shipments are watched
- Register a webhook
- What Zenkraft sends
- Delivery and retries
- Recommended handler architecture
- Deduplication
- Ordering and current status
- Signing key rotation, replay and secrets
- Verification snippets

## Which shipments are watched

- Shipments created with `POST /ship` are subscribed automatically, for carriers with a tracking API and while you
  have an active webhook. **Test shipments are not tracked proactively**, so expect few or no webhooks for them.
- Any other tracking number is subscribed the first time you call `POST /track` for it with `"webhooks": true`
  (the default). Send `"webhooks": false` to track once without subscribing.
- Subscriptions stop for delivered and cancelled shipments.
- Checkpoints you push yourself with `PUT /track` trigger webhooks immediately.

## Register a webhook

```json
POST /webhook
{"webhook": {
  "callback": "https://example.com/zenkraft/webhooks",
  "name": "prod tracking",
  "events": ["shipment.delivered", "shipment.exception"],
  "headers": [{"name": "X-My-Token", "value": "<secret from your config>"}],
  "trigger_mode": "checkpoint",
  "shipping_account_id": 5190163571408896
}}
```

| Field | Notes |
|---|---|
| `callback` | Required. A publicly reachable `https` URL. Localhost, URLs ending in "internal", example domains and Zenkraft domains are rejected. Check one first with `GET /webhook/callback/validate?url=<url>` → `{"status": true or false}` |
| `events` | Optional filter. Empty or omitted means all events. Values: `shipment.<stage>` and `return.<stage>`, where `<stage>` is a lowercase `tracking_stage`: `creation_pending`, `created`, `picked_up`, `in_transit`, `out_for_delivery`, `driver_assigned`, `checked_in`, `delivered`, `shipment_voided`, `exception` |
| `trigger_mode` | `checkpoint` (default): called for every new checkpoint, including stage changes. `stage`: called only when `tracking_stage` changes |
| `headers` | Extra headers Zenkraft adds to each call, e.g. a shared secret for your gateway. Stored by Zenkraft: use a dedicated value, not another system's credential |
| `shipping_account_id` | **Integer** (a JSON number, not a string). Only this shipping account's shipments. Omit for all |
| `format`, `api_version` | `json` and `v1`, the only values |

The response is `{"webhook": {"id": ..., ...}}`. `POST` with the same callback and shipping account returns the
existing webhook instead of creating another, so it's safe to run at deploy time. Update with
`PUT /webhook/{id}` (same body), list with `GET /webhook`, remove with `DELETE /webhook/{id}`. These are
account-wide changes: make them deliberately, not as a side effect of testing.

For several tenants or brands, register one webhook per shipping account (with tenant-specific callback paths or
headers) so your handler knows which tenant an event belongs to.

## What Zenkraft sends

`POST <callback>` with a JSON body and these headers:

| Header | Value |
|---|---|
| `Content-Type` | `application/json` |
| `X-Zenkraft-Hmac-SHA256` | base64( HMAC-SHA256( key = your Zenkraft API key, message = raw request body ) ) |
| `X-Zenkraft-Webhook-Id` | ID of the webhook subscription that fired |
| your `headers` | As registered |

There is **no event ID and no timestamp header**.

Tracking events have the same shape as a `/track` response, for example (abridged):

```json
{
  "carrier": "ups_rest",
  "tracking_number": "1Z999AA10123456784",
  "reference_number": "ORDER-10042-1",
  "tracking_stage": "OUT_FOR_DELIVERY",
  "status": "On carrier vehicle for delivery",
  "delivered": false,
  "estimated_delivery": "2026-12-10 00:00:00+00:00",
  "checkpoints": [
    {"time": "2026-12-10T07:16:00.000-0400", "tracking_stage": "OUT_FOR_DELIVERY",
     "status": "On carrier vehicle for delivery", "status_code": "OD", "description": "On carrier vehicle for delivery",
     "location": {"city": "CUMBERLAND", "state": "MD", "postal_code": "21502", "country": "US"}},
    {"time": "2026-12-09T22:13:00.000-0400", "tracking_stage": "IN_TRANSIT",
     "status": "At local carrier facility", "status_code": "AR", "description": "At local carrier facility",
     "location": {"city": "CUMBERLAND", "state": "MD", "postal_code": "21502", "country": "US"}}
  ],
  "custom": {}
}
```

- Checkpoints are newest first. Proof-of-delivery images, when a carrier provides them, arrive as URLs.
- Tracking payloads don't include the Zenkraft shipment `id`, the shipping account or `is_return`: identify the
  shipment by `carrier` + `tracking_number` (and `reference_number`), mapped to your own record.
- **Return events** carry the return object instead: `id`, `created`, `customer_id`, `order_id`, `return_method`,
  `shipment` (`id`, `tracking_number`, `reference_number`, `status`, `label`), `pickup`, `custom`,
  `return_lines`. They have no top-level `tracking_stage`; tell the two kinds apart by that.
- Don't assume a `checkpoints` array or a `tracking_stage` is always present.
- Payloads contain names, addresses and other personal data. Store what you need and protect it.

## Delivery and retries

- Zenkraft waits **5 seconds** for your response. A non-2xx status or a timeout counts as a failure.
- A failed call is retried a few times, spread over several hours. After the last attempt the update is not
  resent, so if your endpoint was down for longer, call `POST /track` (with `"webhooks": false`) for the affected
  shipments to catch up.
- Delivery is **at least once**, and calls can arrive **out of order**.

## Recommended handler architecture

1. **Route order:** read the **raw body** on this route before any global JSON body parser runs
   (`express.raw()` on the route, registered before `app.use(express.json())`; `await request.body()` in
   FastAPI; `request.get_data()` in Flask; `request.body` in Django).
2. **Size limit:** reject bodies over a sane limit (e.g. 1 MiB) with 413 before doing anything else.
3. **Verify** the signature over the raw bytes (constant-time, bytes comparison). Missing, malformed or
   wrong → 401. Never let a malformed header raise an exception (500 makes Zenkraft retry).
4. **Parse** the JSON; not an object → 400.
5. **Persist durably** (database row or durable queue) the raw payload plus: delivery key, webhook id, kind
   (tracking/return), received time. Only **after** the write succeeds return `200`. If the write fails, return
   500 so Zenkraft retries. All of this must finish well within 5 seconds.
6. **Process asynchronously** in a worker: dedupe, update shipment state, notify customers. Failed processing
   goes to a retry/dead-letter queue, not back to Zenkraft.
7. **Monitor:** signature failures, 5xx rate, queue depth/age, dead letters, and "no webhooks received for N
   hours" (it can mean your endpoint or subscription broke).

Complete handlers: `templates/python/webhook_fastapi.md` and `templates/typescript/webhookExpress.md`, both built
on a framework-agnostic `handle_webhook` / `handleWebhook` in the client templates.

## Deduplication

There's no event ID, so build keys from the payload:

- **Delivery key** = SHA-256 of the raw body. A retried delivery is byte-identical, so a unique constraint on this
  key drops exact redeliveries at ingestion.
- **Checkpoint key** for idempotent history: SHA-256 of `carrier | tracking_number | kind | time | status_code |
  tracking_stage | description`, one per checkpoint. Upsert every checkpoint of every delivery by this key: a
  delivery can contain several new checkpoints, and two deliveries can overlap.
- **Return events**: key on return `id` + `shipment.tracking_number` + `shipment.status`.
- Scope keys by tenant/shipping account in your own data model if tracking numbers could repeat across carriers
  or accounts (include `carrier` at least).
- Keep keys at least as long as the retry window (days are plenty); longer if you also replay old events.

## Ordering and current status

- Keep the **history** (every checkpoint, deduped) separately from the **current status**.
- Compute the current status from the newest checkpoint by **parsed timestamp** (the `time` values carry offsets;
  never compare them as strings). Ties: keep the existing status, or prefer the later delivery.
- Stages are not strictly linear: `EXCEPTION` can be followed by `IN_TRANSIT` or `DELIVERED`, and a failed
  delivery attempt goes back to `OUT_FOR_DELIVERY`. Don't block "backward" moves in general.
- Treat `DELIVERED` and `SHIPMENT_VOIDED` as terminal for business actions (don't re-trigger "delivered" emails),
  but still store later checkpoints as history; a carrier can correct a delivery scan.
- An older event arriving late updates history only, not the current status.
- Use `tracking_stage` for logic; `status` and `description` are carrier text for display.

## Signing key rotation, replay and secrets

- The signing key is your Zenkraft **API key**. When you rotate it, deploy a handler that accepts signatures from
  **both** the old and new key, switch the key in Zenkraft, and remove the old key after the retry window
  (a day). The templates accept a list of keys for this.
- HMAC proves the body came from someone with the key; it **doesn't prevent replay** (no timestamp or nonce is
  signed). Mitigate with the delivery-key dedupe, HTTPS only, and processing that's safe to repeat. A registered
  custom header adds a second secret but is static too.
- Keep the key server-side in a secret manager; never log headers or the key.

## Verification snippets

Both take the API key as a parameter: load it from your secret manager at startup and pass it in.

Python (framework-agnostic; returns False instead of raising on odd headers):

```python
import base64, hashlib, hmac

def verify_zenkraft_signature(api_key: str, raw_body: bytes, header_value: str | None) -> bool:
    expected = base64.b64encode(hmac.new(api_key.encode(), raw_body, hashlib.sha256).digest())
    try:
        given = (header_value or "").encode("ascii")
    except UnicodeEncodeError:
        return False
    return hmac.compare_digest(expected, given)  # bytes vs bytes: never raises
```

Express (Node 20+), verification only. The full handler that persists before acknowledging is in
`templates/typescript/webhookExpress.md`:

```ts
import crypto from "node:crypto";
import express from "express";

declare const apiKey: string; // your Zenkraft API key, loaded from your secret manager
const app = express();
// Register this route BEFORE any app.use(express.json()).
app.post("/zenkraft/webhooks", express.raw({ type: "*/*", limit: "1mb" }), async (req, res) => {
  const expected = crypto.createHmac("sha256", apiKey).update(req.body).digest();
  const given = Buffer.from(req.get("X-Zenkraft-Hmac-SHA256") ?? "", "base64");
  if (given.length !== expected.length || !crypto.timingSafeEqual(given, expected)) return res.sendStatus(401);
  try {
    await saveDurably(req.body); // your DB/queue write; must succeed before 200
  } catch {
    return res.sendStatus(500); // Zenkraft retries later
  }
  res.sendStatus(200);
});
```
