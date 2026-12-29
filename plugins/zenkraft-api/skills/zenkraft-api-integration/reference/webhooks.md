# Tracking webhooks

Zenkraft watches your shipments and POSTs tracking updates to your callback URL, so you don't poll `/track`.

- Shipments created with `/ship` are subscribed automatically if the carrier has a tracking API and you have an active
  webhook. Test shipments are not tracked proactively.
- Other tracking numbers are subscribed by the first `POST /track` unless it has `"webhooks": false`.
- Delivered and cancelled shipments stop. `PUT /track` checkpoints fire webhooks immediately.

## Register

`POST /webhook` with a `webhook` object:

| Field | Notes |
|---|---|
| `callback` | Required. Public `https` URL. Localhost, example and Zenkraft domains are rejected. Check it first with `GET /webhook/callback/validate` and the `url` query parameter |
| `name` | Your label |
| `events` | Optional filter; empty means all. `shipment.` or `return.` plus a lowercase `tracking_stage`, e.g. `shipment.delivered`, `shipment.exception` |
| `trigger_mode` | `checkpoint` (default): every new checkpoint. `stage`: only when `tracking_stage` changes |
| `headers` | Array of `name` and `value` added to each call. Use a dedicated secret, not another system's credential |
| `shipping_account_id` | **Integer**, not a string. Omit for all accounts |

Posting the same callback and shipping account returns the existing webhook. Update with `PUT /webhook/{id}`, list with
`GET /webhook`, remove with `DELETE /webhook/{id}`. For several tenants, register one webhook per shipping account.

## What arrives

A JSON POST with `X-Zenkraft-Webhook-Id` (the subscription), your own headers, and the signature
`X-Zenkraft-Hmac-SHA256`. There is **no event ID and no timestamp header**.

- **Tracking events** look like a `/track` response: `carrier`, `tracking_number`, `reference_number`,
  `tracking_stage`, `status`, `delivered`, `estimated_delivery`, `checkpoints` (newest first), `custom`. They don't
  include the Zenkraft shipment id or shipping account: match on carrier and tracking number.
- **Return events** carry the return object (`id`, `order_id`, `return_method`, `shipment`, `return_lines`) and have no
  top-level `tracking_stage`. Tell the two apart by that.
- Don't assume `checkpoints` or `tracking_stage` is present. Payloads contain personal data.

Zenkraft waits **5 seconds**. A timeout or non-2xx is retried a few times over several hours, then dropped: catch up
with `POST /track` and `"webhooks": false`. Delivery is **at least once** and can be **out of order**.

## Verify the signature

The header is the base64 encoding of HMAC-SHA256 over the **raw request body**, keyed with your Zenkraft API key.

- Compute it over the raw bytes, before any JSON parsing. Express: use `express.raw()` on this route, registered before
  `express.json()`. FastAPI: `await request.body()`. Flask: `request.get_data()`. Django: `request.body`.
- Compare as bytes in constant time (Python `hmac.compare_digest`, Node `crypto.timingSafeEqual` after a length check).
- A missing or malformed header is a 401 and must never throw: a 500 makes Zenkraft retry.
- When rotating the API key, accept signatures from both keys for a day.
- The signature doesn't prevent replay. Rely on deduplication and repeatable processing.

## Handler

1. Limit the body size (1 MiB, else 413), verify (401), parse (400 if not an object).
2. Persist the raw payload durably, **then** return 200. If the write fails, return 500 so Zenkraft retries.
3. Process in a worker with its own retry and dead-letter queue.
4. Alert on signature failures, queue age, and silence (no webhooks for hours).

**Dedupe:** use the SHA-256 of the raw body as delivery key (unique constraint). For history, upsert each checkpoint by
a hash of carrier, tracking number, `time`, `status_code`, `tracking_stage` and `description`. For returns, key on
return id, tracking number and status.

**Current status:** take the newest checkpoint by parsed timestamp (never compare as strings); late older events only
update history. Use `tracking_stage` for logic, never `status` text. Stages can move back (`EXCEPTION` to
`IN_TRANSIT`). Treat `DELIVERED` and `SHIPMENT_VOIDED` as final for business actions.
