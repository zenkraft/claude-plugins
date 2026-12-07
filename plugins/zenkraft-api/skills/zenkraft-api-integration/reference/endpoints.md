# Zenkraft API endpoints

Customer-facing endpoints only. The full machine-readable schema is in `openapi.yaml` (same folder).
For error bodies see `errors.md`, for retry rules see `retries.md`.

## Contents
- Hosts, auth and test mode
- Request conventions
- Endpoint table
- Core flows with examples: shipping accounts, rate, ship, labels, shipment lookup, track, cancel
- Other operations: pickup, manifest, returns, address validation, drop-off points, webhooks

## Hosts, auth and test mode

| Region | Base URL |
|---|---|
| US (default) | `https://api.zenkraft.com` |
| EU | `https://api.eu.zenkraft.com` |

Use the host your Zenkraft account lives on. HTTPS only.

Every request carries the API key in the `zkkey` header (not `Authorization: Bearer`):

```
zkkey: <your API key>
Content-Type: application/json
```

Read the key from the environment variable `ZENKRAFT_API_KEY`. Never hardcode it, log it, or commit it.
The same key also signs webhooks (see `webhooks.md`), so treat it as a secret on the server side only.
Do not call the API from a browser or mobile app with the key.

**Test mode.** There is no separate sandbox host. Send `"test": true` inside the operation object
(`shipment`, `track`, `cancel`, `pickup`, ...) to route the call to the carrier's test servers.
If you omit `test`, the shipping account's own test setting applies. Never ship a parcel with a test label.

## Request conventions

- Bodies are JSON, wrapped in one top-level key naming the operation:
  `{"shipment": {...}}` for `/rate` and `/ship`, `{"track": {...}}`, `{"cancel": {...}}`,
  `{"pickup": {...}}`, `{"manifest": {...}}`, `{"validate": {...}}`, `{"dopu": {...}}`,
  `{"webhook": {...}}`, `{"shipping_account": {...}}`.
- `shipping_account` (string) is required in every carrier operation. It is the shipping account ID
  returned by `/shippingaccount`. The shipping account decides the carrier.
- `carrier` (the carrier slug) is optional. If you send it, it must match the shipping account's carrier,
  otherwise you get `shipping_account_wrong_carrier`.
- Service, packaging, special-service and field values are **slugs** from the carrier meta
  (`carriers-and-meta.md`), not the carrier's native codes.
- `"debug": true` stores the request/response trace on Zenkraft's side, which helps support investigate.
  Use it while developing or when reproducing an issue.
- Every response carries an `X-Request-ID` header. Log it and include it when contacting support.

## Endpoint table

| Method & path | Purpose | Safe to retry? |
|---|---|---|
| `GET /meta/carriers` | List carriers, or full meta for some (`?carriers=a,b`) | yes |
| `GET /meta/carrier/{slug}` | Full meta for one carrier | yes |
| `GET /meta/carrier/{slug}/{field}` | One meta section, e.g. `service_types` | yes |
| `GET /shippingaccount` | List shipping accounts | yes |
| `POST /shippingaccount` | Create a shipping account (carrier credentials) | check first |
| `GET/PUT/DELETE /shippingaccount/{id}` | Read / update / delete a shipping account | GET yes |
| `POST /rate` | Get rates | yes |
| `POST /ship` | Create a shipment and labels (single object or batch array) | **no, see retries.md** |
| `GET /ship/{shipment_id}` | Shipment status | yes |
| `PATCH /ship` | Upload trade documents (before or after shipping, carrier-dependent) | no |
| `GET /shipments` | List your shipments, newest first; search by tracking or reference number | yes |
| `GET /shipments/{id}` | Shipment details with cached tracking checkpoints | yes |
| `POST /track` | Track one shipment or a batch (array) | yes |
| `PUT /track` | Push your own checkpoints for a tracking number (fires webhooks) | yes (same checkpoints) |
| `POST /cancel` | Void a shipment | see retries.md |
| `POST /pickup/availability` | Pickup time slots | yes |
| `POST /pickup` | Book a pickup, or cancel one with a `cancel` body | no |
| `POST /manifest` | Manifest (close out) a list of shipments | yes: the same tracking-number set returns the existing manifest |
| `GET /manifest`, `GET /manifest/{id}` | List / fetch manifests | yes |
| `POST /validate_address` | Validate and correct an address | yes |
| `POST /dopu` | Find carrier drop-off / pickup points | yes |
| `GET/POST /location`, `PUT /location/{id}` | Your locations (warehouses, stores, drop-off points) | GET yes; POST: list first |
| `GET/POST /return_methods`, `PUT/DELETE /return_methods/{id}` | Return methods for the returns flow | GET yes |
| `GET/POST /returns`, `POST /returns/confirm`, `GET/PATCH/DELETE /returns/{id}` | Returns flow | GET yes |
| `GET/POST /webhook`, `GET/PUT/DELETE /webhook/{id}` | Webhook subscriptions | GET yes; POST is deduped |
| `GET /webhook/callback/validate?url=` | Check a callback URL is acceptable | yes |

## Shipping accounts

A shipping account holds the carrier credentials. Create it once, store its ID, and pass it as
`shipping_account` on every call.

```json
POST /shippingaccount
{"shipping_account": {
  "name": "UPS main",
  "carrier": "ups_rest",
  "country": "US",
  "test": true,
  "auth": {"account_number": "..."},
  "defaults": {"dim_units": "IN", "weight_units": "LB", "label_type": "PDF"}
}}
```

The `auth` fields differ per carrier: read them from `GET /meta/carrier/{slug}/auth`. Some carriers use OAuth
tokens rather than static credentials. If you can't fill an `auth` field, ask the user or Zenkraft support
rather than guessing.

## Rate

```json
POST /rate
{"shipment": {
  "shipping_account": "5190163571408896",
  "test": true,
  "ship_date": "2026-12-08",
  "sender":    {"name": "Warehouse", "street1": "100 Commerce Dr", "city": "Columbus", "state": "OH", "postal_code": "43215", "country": "US", "phone": "5555550100"},
  "recipient": {"name": "Jane Doe", "street1": "1 Market St", "city": "San Francisco", "state": "CA", "postal_code": "94105", "country": "US", "phone": "5555550101"},
  "packaging": "your_packaging",
  "dim_units": "IN", "weight_units": "LB", "currency": "USD",
  "packages": [{"weight": 4.2, "length": 11, "width": 8.5, "height": 5, "value": 25}]
}}
```

Omit `service` to get all services, or set it to get one. Response:

```json
{"rates": [{"service_name": "UPS Ground", "service_type": "ups_ground", "total_cost": "12.34",
            "currency": "USD", "transit_days": 3, "estimated_date": "2026-12-11", "delivery_day": "Fri"}]}
```

`service_type` from a rate is the `service` you pass to `/ship`. `total_cost` is a **string**.
Optional fields vary per carrier: see the carrier's `rate.fields` in meta.
Optional query `?sort_by=total_cost&order=asc|desc`.

## Ship

Same shape as rate, plus `service`, `label_type`, references and anything the carrier meta requires:

```json
POST /ship
{"shipment": {
  "shipping_account": "5190163571408896",
  "test": true,
  "service": "ups_ground",
  "label_type": "PDF",
  "include_base64_label": true,
  "references": [{"type": "reference_1", "value": "ORDER-10042-1"}],
  "sender": {...}, "recipient": {...},
  "packaging": "your_packaging", "dim_units": "IN", "weight_units": "LB", "currency": "USD",
  "packages": [{"weight": 4.2, "length": 11, "width": 8.5, "height": 5, "value": 25}]
}}
```

- International shipments need `customs_items` (and often carrier customs fields): see `gotchas.md`.
- Put a unique client reference in `references[0].value`. Zenkraft stores it as the shipment's
  reference number, and it is how you find the shipment again after a timeout (`retries.md`).
- Batch: send a JSON **array** of `{"shipment": {...}}` objects. You get an array of results in the same order,
  each either a success or `{"error": {...}}`. Handle each item on its own.

Response (abridged):

```json
{"shipment": {
  "id": "c6a887ca061b42d1bf4d24d478c5dfa3",
  "tracking_number": "1Z999AA10123456784",
  "costs": {"base_charge": 10.0, "net_charge": 12.34, "taxes": 0, "surcharges": 2.34, "discounts": 0},
  "packages": [{"weight": 4.2, "tracking_number": "1Z999AA10123456784", "label": "<base64 or URL>"}],
  "shipping_documents": [{"description": "Commercial Invoice", "document_type": "PDF", "document": "<base64>"}],
  "context": {}
}}
```

Store `shipment.id` (Zenkraft ID) and `tracking_number` (carrier ID) right away.

### Labels
- The labels are on `shipment.packages[i].label`, one per package. A multi-package shipment returns several labels.
  `combined_labels: true` asks for them merged where the carrier supports it.
- `include_base64_label: true` returns base64 label data. Otherwise `label` is a URL to the stored label.
  Download and store labels as soon as you get them. Don't rely on a label URL staying valid forever.
- Decode base64 to bytes and write the file with the extension of `label_type` (`.pdf`, `.png`, `.zpl`, ...).
  ZPL/EPL are printer commands (text), so send them to the thermal printer as they are.
- Supported `label_type` values and `label_size` values differ per carrier: read the carrier's `label_types` meta.
- Customs and other documents come back in `shipping_documents` (base64).

## Shipment lookup

- `GET /ship/{shipment_id}`: current status of a shipment created through `/ship`.
- `GET /shipments?tracking_number=<text>&type=outbound|return&page=1&page_size=20` lists your shipments,
  newest first. `tracking_number` is a **substring** search over both tracking number and reference number.
  `page_size` is at most 100. The response is `{"shipments": [...]}`: there is no total or next-page flag, so a
  page shorter than `page_size` is the last one. Each item has `id`, `tracking_number`, `reference_number`,
  `carrier`, `status`, `created` and `is_return`. Test shipments are included.
- `GET /shipments/{id}` adds `updated`, `shipping_account_id`, `estimated_delivery` and `checkpoints`.

## Track

```json
POST /track
{"track": {"shipping_account": "5190163571408896", "tracking_number": "1Z999AA10123456784"}}
```

Or track by `reference_number` (with `ship_date` where the carrier needs it). Options: `checkpoints`
(default true), `refresh` (default false: Zenkraft may return a recent cached result, so set true to force a
live carrier call), `locale`. Batch: send an array of `{"track": {...}}`.

Response: `tracking_number`, `carrier`, `status` (latest description), `tracking_stage` (normalized,
see below), `delivered`, `estimated_delivery`, `delivery_date`, `checkpoints[]` (`time`, `description`,
`status`, `status_code`, `tracking_stage`, `location`).

`tracking_stage` values: `CREATION_PENDING`, `CREATED`, `PICKED_UP`, `IN_TRANSIT`, `OUT_FOR_DELIVERY`,
`DRIVER_ASSIGNED`, `CHECKED_IN`, `DELIVERED`, `SHIPMENT_VOIDED`, `EXCEPTION`. Branch on `tracking_stage`,
never on the carrier's free-text `status`.

Test tracking numbers (any shipping account; no carrier call): `TEST100000001` CREATED,
`TEST100000002` PICKED_UP, `TEST100000003` IN_TRANSIT, `TEST100000004` OUT_FOR_DELIVERY,
`TEST100000005` DELIVERED, `TEST100000006` EXCEPTION.

Prefer webhooks to polling (`webhooks.md`). If you poll, poll slowly (hours, not seconds) and stop at
`DELIVERED` or `SHIPMENT_VOIDED`.

## Push your own tracking events

`PUT /track` with `{"shipping_account": "...", "tracking_number": "...", "checkpoints": [{"status": "...",
"time": "2026-12-08T10:00:00Z", "tracking_stage": "DELIVERED", "description": "...", "status_code": "...",
"location": {...}}]}` (not wrapped in `track`). It stores your checkpoints for that tracking number and
triggers your webhooks. Use it for deliveries you track yourself (e.g. own fleet), so all tracking flows
through one webhook handler.

## Cancel

```json
POST /cancel
{"cancel": {"shipping_account": "5190163571408896", "tracking_number": "1Z999AA10123456784"}}
```

HTTP 200 means the carrier accepted the void. The body is carrier-specific. Zenkraft marks the shipment
`SHIPMENT_VOIDED` and webhooks fire. Some carriers cannot void after pickup or after manifesting. Their
refusal comes back as a carrier error.

## Trade documents (PATCH /ship)

`PATCH /ship` with `{"shipping_account": "...", "documents": [{"document": "<base64>", "document_type": "pdf", ...}]}`:
- without `tracking_number`, Zenkraft stores the documents and returns their `id`s. Pass them as
  `shipment.documents[].id` in `/ship` (paperless trade, carrier-dependent).
- with `tracking_number`, the documents are sent to the carrier for an existing shipment, where the carrier
  supports post-shipment upload.
Which document types are accepted is in the carrier's `document_fields` meta.

## Pickup

- `POST /pickup/availability`: available windows for a location and date range.
- `POST /pickup` with `{"pickup": {shipping_account, location (with location_type, phone), time: {date,
  ready_time, close_time}, shipments: [...], dim_units, weight_units}}`. The response has
  `confirmation_number` and `id`.
- Cancel a pickup: `POST /pickup` with `{"cancel": {...}}` (see `cancel_pickup` in openapi.yaml).
- Carrier-specific pickup fields are in `pickup_custom_fields` and `pickup_service_types` meta.

## Manifest

For carriers that need an end-of-day manifest:
`POST /manifest` with `{"manifest": {"shipping_account": "...", "tracking_numbers": ["...", "..."]}}`.
Posting the same set of tracking numbers again returns the existing manifest instead of creating a new one.
`GET /manifest/{id}` fetches it.
A large manifest may return `carrier_large_manifest`, which means it's being built in the background:
retry `GET` later with the `manifest_id` from `error.detail`.

## Returns

1. Create the location returns go to (`POST /location`) if you don't have one, then set up return methods
   (`/return_methods`) with its `location_id`. Return methods decide which carrier/service a return uses.
2. `POST /returns` creates a draft return group, and `POST /returns/confirm` confirms it and creates the labels.
3. `GET /returns/{id}`, `PATCH /returns/{id}`, `DELETE /returns/{id}`. PATCH with
   `shipment.status = "SHIPMENT_VOIDED"` voids the return shipment.

For a one-off return label without the returns flow, call `/ship` with `"type": "return"`. The carrier's
`custom_fields` may offer a return-service option (e.g. UPS `return_service_code`).

## Locations

Locations are your own sites: warehouses or distribution centres (`dc`), stores (`store`) and drop-off points
(`drop_off`). Return methods reference them by `location_id`.

```json
POST /location
{"location": {
  "name": "East DC", "company": "Acme Inc", "type": "dc",
  "street1": "100 Commerce Dr", "city": "Columbus", "state": "OH", "postal_code": "43215", "country": "US",
  "phone": "5555550100", "email": "dc-east@acme-corp.com",
  "timezone": "America/New_York", "cutoff_hours": 16, "cutoff_minutes": 30
}}
```

Returns `201` with `{"location": {"id": "...", ...}}`. `GET /location` lists them (`{"locations": [...]}`), and
`PUT /location/{id}` with the same body updates one. There is no delete endpoint.

## Address validation

```json
POST /validate_address
{"validate": {"address": {...location...}, "validate_phone": false, "validate_email": false}}
```

Returns `{"address": {...corrected...}, "fixed": true|false}`. When `fixed` is true, show the user the
corrected address before using it.

## Drop-off / pickup points

`POST /dopu` with `{"dopu": {...}}` returns nearby carrier service points (see `dopu` in openapi.yaml).

## Webhooks

See `webhooks.md`.
