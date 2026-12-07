# Tracking webhooks

Zenkraft watches your shipments' tracking and POSTs updates to your callback URL. That replaces
polling `/track`.

## Which shipments are watched

- Shipments created with `POST /ship` are subscribed automatically (for carriers with a tracking API).
- Any other tracking number is subscribed the first time you call `POST /track` for it with
  `"webhooks": true` (the default). Send `"webhooks": false` to track once without subscribing.
- Checkpoints you push yourself with `PUT /track` trigger webhooks immediately.

## Register a webhook

```json
POST /webhook
{"webhook": {
  "callback": "https://your-domain.com/zenkraft/webhooks",
  "name": "prod tracking",
  "events": ["shipment.delivered", "shipment.exception"],
  "headers": [{"name": "X-My-Token", "value": "<secret from your config>"}],
  "trigger_mode": "checkpoint",
  "shipping_account_id": "5190163571408896"
}}
```

| Field | Notes |
|---|---|
| `callback` | Required. A publicly reachable `https` URL. Localhost, URLs ending in "internal", example domains and Zenkraft domains are rejected. Check one first with `GET /webhook/callback/validate?url=<url>` → `{"status": true or false}` |
| `events` | Optional filter. Empty or omitted means all events. Values: `shipment.<stage>` and `return.<stage>`, where `<stage>` is a lowercase `tracking_stage`: `creation_pending`, `created`, `picked_up`, `in_transit`, `out_for_delivery`, `driver_assigned`, `checked_in`, `delivered`, `shipment_voided`, `exception` |
| `trigger_mode` | `checkpoint` (default): called for every new checkpoint, including stage changes. `stage`: called only when `tracking_stage` changes |
| `headers` | Extra headers Zenkraft adds to each call, e.g. a shared secret for your gateway |
| `shipping_account_id` | Only this shipping account's shipments. Omit for all |
| `format`, `api_version` | `json` and `v1`, the only values |

The response is `{"webhook": {"id": ..., ...}}`. `POST` with the same callback and shipping account returns the
existing webhook instead of creating another, so it's safe to run at deploy time. Update with
`PUT /webhook/{id}` (same body), list with `GET /webhook`, remove with `DELETE /webhook/{id}`.

## What Zenkraft sends

`POST <callback>` with a JSON body and these headers:

| Header | Value |
|---|---|
| `Content-Type` | `application/json` |
| `X-Zenkraft-Hmac-SHA256` | base64( HMAC-SHA256( key = your Zenkraft API key, message = raw request body ) ) |
| `X-Zenkraft-Webhook-Id` | ID of the webhook subscription that fired |
| your `headers` | As registered |

The body has the same shape as a `/track` response, for example (abridged):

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
  "shipment": {},
  "packages": []
}
```

Checkpoints are newest first. Proof-of-delivery images, when a carrier provides them, arrive as URLs.
Return events carry the return object instead of a tracking result. Handle both by checking for
`tracking_stage`.

## Delivery and retries

- Zenkraft waits **5 seconds** for your response. A non-2xx status or a timeout counts as a failure.
- A failed call is retried a few times in a staggered way over the course of the day. After the last attempt
  the update is not resent, so if your endpoint was down for long, call `/track` for affected shipments.
- Delivery is **at least once**, and calls can arrive **out of order**.

## Recommended handler

1. **Verify** the signature over the **raw body bytes** before parsing JSON. Compute
   base64(HMAC-SHA256(ZENKRAFT_API_KEY, raw_body)) and compare it with the header in constant time.
   Reject with 401 on a mismatch. Don't re-serialise the JSON first, because it changes the bytes.
2. **Ack fast:** store the raw payload (or put it on a queue) and return `200` immediately, well under 5 s.
3. **Process async** in a worker.
4. **Dedupe:** there is no event-ID header. Build a key from `tracking_number` + `tracking_stage` + the
   newest checkpoint's `time` + `status_code`, and ignore keys you've already processed.
5. **Order:** compare the newest checkpoint `time` with what you stored, and never move a shipment
   "backwards" (e.g. from `DELIVERED` to `IN_TRANSIT`) because of a late delivery.
6. Use `tracking_stage` for business logic. `status` and `description` are carrier text for display.

Express (Node 18+), verification only:

```ts
import crypto from "node:crypto";
import express from "express";

const app = express();
app.post("/zenkraft/webhooks", express.raw({ type: "application/json" }), (req, res) => {
  const expected = crypto
    .createHmac("sha256", process.env.ZENKRAFT_API_KEY!)
    .update(req.body) // raw Buffer
    .digest("base64");
  const given = req.get("X-Zenkraft-Hmac-SHA256") ?? "";
  const ok =
    given.length === expected.length &&
    crypto.timingSafeEqual(Buffer.from(given), Buffer.from(expected));
  if (!ok) return res.sendStatus(401);
  enqueue(JSON.parse(req.body.toString("utf8"))); // your queue
  res.sendStatus(200);
});
```

Python (framework-agnostic):

```python
import base64, hashlib, hmac, os

def verify_zenkraft_signature(raw_body: bytes, header_value: str) -> bool:
    key = os.environ["ZENKRAFT_API_KEY"].encode()
    expected = base64.b64encode(hmac.new(key, raw_body, hashlib.sha256).digest()).decode()
    return hmac.compare_digest(expected.encode(), (header_value or "").encode())  # bytes: safe for any header
```

Django: use `request.body`. Flask: `request.get_data()`. FastAPI: `await request.body()`.
Fuller versions are in `templates/`.

Note: the signing key is the account API key. If you rotate the API key, deploy the new key to your webhook
handler at the same time.
