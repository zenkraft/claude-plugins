---
name: zenkraft-api-integration
description: Build, debug and review integrations with the Zenkraft multi-carrier shipping API (api.zenkraft.com). Use whenever code or questions involve Zenkraft, or shipping through Zenkraft with carriers such as UPS, FedEx, DHL or USPS - creating shipping labels (/ship), rating and comparing carrier rates (/rate), tracking and tracking webhooks, returns, pickups, manifests/end-of-day close, address validation, drop-off points, carrier service codes, packaging and special services from /meta/carriers, customs for international shipments, Zenkraft error codes, timeouts and safe retries of /ship. Also use when a user pastes a Zenkraft request, response or error, or asks how to call the Zenkraft API from Python, TypeScript/Node or another language.
license: MIT
---

# Zenkraft API integration

Zenkraft is one REST API in front of many shipping carriers. You send one request shape, and Zenkraft maps it to
the carrier. This skill helps you write correct client code and debug calls. It works without network
access: everything needed is in `reference/` and `templates/`.

## Ground rules

- **Auth:** header `zkkey: <key>`, key read from the env var `ZENKRAFT_API_KEY`. Never hardcode, print or
  log the key. Never put it in browser/mobile code. It also signs webhooks.
- **Hosts:** `https://api.zenkraft.com` (US) or `https://api.eu.zenkraft.com` (EU), whichever the account is on.
  There is no separate sandbox host. Use `"test": true` in the request body for carrier test mode.
  Default generated code to test mode, and make going live an explicit config change.
- **Never guess carrier specifics.** Service, packaging, special-service, reference and field values are
  per-carrier **slugs** from the meta API (`GET /meta/carrier/{slug}`). If you can't fetch meta, write code that
  reads it and tell the user which sections to check. Don't invent slugs.
- **Errors are HTTP 400 with `error.code`.** Retry decisions come from the code, not the HTTP status.
- **`/ship` is not idempotent.** Never auto-retry it without the lookup in `reference/retries.md`.
- Only use documented endpoints (`reference/endpoints.md`). Don't suggest endpoints or headers that aren't there
  (no idempotency-key header, no OAuth bearer token, no sandbox host).

## Workflow for an integration

Work through these in order. Each step points to the reference with the details.

1. **Shipping account.** Every carrier call needs `shipping_account` (an ID). List accounts with
   `GET /shippingaccount`, or create one with `POST /shippingaccount`. Credentials fields are in the carrier's
   `auth` meta. The shipping account fixes the carrier. → `reference/endpoints.md` (Shipping accounts)
2. **Carrier meta.** `GET /meta/carrier/{slug}`. Cache it. Read `service_types`, `packaging_types`,
   `special_services`, `custom_fields`, `billing_fields`, `customs`, `references` and `label_types`. Build
   carrier-specific fields from it with the `node` → JSON-location rules. → `reference/carriers-and-meta.md`
3. **Rate** (optional). `POST /rate` with `{"shipment": {...}}`. Each rate's `service_type` is the `service` for
   `/ship`. → `reference/endpoints.md` (Rate)
4. **Ship.** `POST /ship`. Set a unique client reference in `references[0]` and persist it before the call.
   Use a client timeout above 150 s. → `reference/endpoints.md` (Ship), `reference/retries.md`
5. **Labels.** Save `packages[].label` (base64 or URL), `shipping_documents`, `shipment.id` and
   `tracking_number` immediately. → `reference/endpoints.md` (Labels), `reference/gotchas.md` (Labels)
6. **Tracking.** Prefer webhooks (`POST /webhook`). Verify the HMAC, ack fast, process async, dedupe.
   Use `POST /track` for on-demand status. → `reference/webhooks.md`
7. **After shipping, as needed:** `/cancel` (void), `/pickup` and `/pickup/availability`, `/manifest`
   (end-of-day), returns (`/location`, `/return_methods`, `/returns`), `/validate_address` (before ship),
   `/dopu` (service points). → `reference/endpoints.md`
8. **Errors and retries.** Classify by `error.code`: fix the request, retry with backoff, or back off and
   contact support. → `reference/errors.md`, `reference/retries.md`

## Writing client code

- Start from the templates and adapt them to the user's stack. Don't rewrite from scratch:
  - Python (`httpx`): `templates/python/zenkraft_client.py`
  - TypeScript (Node 18+, `fetch`): `templates/typescript/zenkraftClient.ts`
  Both include env-var auth, a region switch, test mode, per-operation timeouts, retries only for safe
  operations, typed error parsing, a duplicate-safe `ship`, `track`, `cancel` and webhook signature verification.
- For other languages, port the same structure: one request helper, an error type carrying `code`, `message`,
  `detail` and `request_id`, a retry policy keyed by operation and error code, and the duplicate-safe ship.
- Keep the template's comments and safeguards (timeouts, no retry on `/ship` without lookup, constant-time
  signature compare) when adapting.
- Frameworks: put the client in a service module, read config from settings or env, and run `/ship` in a
  background job when a request handler can't wait about 3 minutes. For webhooks, use the raw request body
  (`request.body` in Django, `express.raw()` in Express).
- Build request bodies from meta data, not hardcoded carrier fields. For a known single carrier, it's fine to
  generate typed constants **from a meta response the user provides**. Say where they came from.
- Map the user's own models carefully: units (uppercase `KG`/`LB`, `CM`/`IN`), ISO-2 countries, state codes,
  phone required on `/ship`. → `reference/gotchas.md`

## Debugging a failing call

When the user shows an error or a failing request:

1. Identify the endpoint and `error.code`, then look the code up in `reference/errors.md`.
2. `schema_validation_error` / `schema_field_required`: the message names the field and object. Check it
   against the carrier meta (slug values, `node`, `maxlength`, `dependency`) and `reference/gotchas.md`.
3. `carrier_exception`: the carrier rejected the data. Translate the carrier's message into the field to fix
   (address, service availability on that lane, missing customs data, account permissions).
4. `carrier_authentication`: the shipping account's carrier credentials are wrong or expired. Not the Zenkraft key.
5. Timeouts and unknown outcomes on `/ship`: follow `reference/retries.md` before any retry.
6. Suggest reproducing with `"test": true, "debug": true` and capturing the `X-Request-ID` response header for
   Zenkraft support (support@zenkraft.com).

Show the corrected request body, not just a description of the fix. If the cause can't be determined from what
you have, say what to check (e.g. the carrier's meta section or a specific field) instead of guessing.

## When you can run code or call the API

Only if the environment allows it and the user has provided `ZENKRAFT_API_KEY`:
- read-only calls are fine to help (`/meta`, `/shippingaccount` GET, `/shipments`, `/track` with test numbers
  `TEST100000001`–`TEST100000006`)
- create shipments only with `"test": true` and only when the user asks
- never call production `/ship`, `/cancel`, `/pickup` or `/manifest` on your own initiative

Without network access, work from `reference/`. Everything there is enough to write and review the code.

## Reference files (load only what the task needs)

| File | Contents |
|---|---|
| `reference/endpoints.md` | Hosts, auth, test mode, endpoint table, request/response examples, labels, tracking stages |
| `reference/carriers-and-meta.md` | Meta API, response shape, field `node` mapping, UPS example, procedure for carrier fields |
| `reference/errors.md` | Error envelope, HTTP statuses, every error code by action, example bodies |
| `reference/retries.md` | Timeouts, retry-safe operations, backoff, duplicate-safe `/ship`, batch handling |
| `reference/webhooks.md` | Registering webhooks, events, payload, signature, delivery retries, handler pattern |
| `reference/gotchas.md` | Units, addresses, references, customs, labels, dates, test mode |
| `reference/openapi.yaml` | Full OpenAPI 3 schema of the public endpoints (large: search it, don't read it whole) |
| `templates/python/`, `templates/typescript/` | Production-shaped client templates |

Support: support@zenkraft.com · API docs: https://zenkraft.com/docs/api
