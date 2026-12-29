# Zenkraft API endpoints

Exact fields: search `openapi.yaml`. Errors: `errors.md`. Retry rules: `retries.md`.

## Basics

- Hosts: `https://api.zenkraft.com` (US) and `https://api.eu.zenkraft.com` (EU). Use the one your account is on.
- Headers: `zkkey` with the API key, and `Content-Type: application/json`. `Authorization: Bearer` doesn't work.
- Bodies are wrapped in one key naming the operation: `shipment` for `/rate` and `/ship`, `track`, `cancel`, `pickup`,
  `manifest`, `validate`, `dopu`, `webhook`, `shipping_account`.
- `shipping_account` (its ID, as a string) is required in every carrier operation and decides the carrier. `carrier` is
  optional and must match it.
- Success is 200, or 201 for `POST /location` and `POST /return_methods`. The API never redirects.
- Log the `X-Request-ID` response header. A 504 doesn't have one.

**Test mode.** Send `"test": true` inside the operation object. If omitted, the shipping account's setting applies, so
always send it. It is the carrier's test system, not an isolated sandbox:
- Check `has_test_server` in meta. Without one, a test call may reach the carrier's production; ask Zenkraft support.
- Test shipments appear in `GET /shipments` next to live ones, unmarked, and aren't tracked proactively.
- Some carriers return every rate as `0.00`: that means no rate available, not free.

## Endpoint table

| Method and path | Purpose | Safe to retry |
|---|---|---|
| `GET /meta/carriers`, `/meta/carrier/{slug}` | Carrier list and carrier meta | yes |
| `GET/POST /shippingaccount`, `GET/PUT/DELETE /shippingaccount/{id}` | Shipping accounts | GET yes |
| `POST /rate` | Rates | yes |
| `POST /ship` | Create shipment and labels, one or a batch array | **no** |
| `GET /ship/{id}` | Carrier status, a few carriers only. Not for labels | yes |
| `PATCH /ship` | Upload trade documents | no |
| `GET /shipments`, `GET /shipments/{id}` | List or search shipments; details with checkpoints | yes |
| `POST /track` | Track one or a batch | yes |
| `PUT /track` | Push your own checkpoints | yes, same data |
| `POST /cancel` | Void a shipment | check first |
| `POST /pickup/availability` | Pickup slots | yes |
| `POST /pickup` | Book a pickup, or cancel one with a `cancel` body | no |
| `POST /manifest`, `GET /manifest`, `GET /manifest/{id}` | Close out shipments; the same set returns the existing manifest | yes |
| `POST /validate_address` | Validate an address | yes |
| `POST /dopu` | Drop-off and pickup points | yes |
| `GET/POST /location`, `PUT /location/{id}` | Your sites | GET yes |
| `GET/POST /return_methods`, `PUT/DELETE /return_methods/{id}` | Return methods | GET yes |
| `GET/POST /returns`, `POST /returns/confirm`, `GET/PATCH/DELETE /returns/{id}` | Returns | GET yes |
| `GET/POST /webhook`, `GET/PUT/DELETE /webhook/{id}` | Webhooks (`webhooks.md`) | yes, POST is deduped |

## Shipping accounts

`POST /shippingaccount` with `shipping_account`: `name`, `carrier` (slug), `country`, `test`, `auth`, and optional
`defaults` (`dim_units`, `weight_units`, `label_type`). The `auth` fields come from `GET /meta/carrier/{slug}/auth`; some
carriers use OAuth. Don't guess them.

## Rate and ship

`/rate` and `/ship` share one shape. `service`, `label_type` and `references` matter for `/ship`; for `/rate` omit
`service` to get all services. Slugs below are examples: take real ones from meta.

```json
{"shipment": {
  "shipping_account": "5190163571408896",
  "test": true,
  "service": "ups_ground",
  "label_type": "PDF",
  "include_base64_label": true,
  "references": [{"type": "reference_1", "value": "ORDER-10042-1"}],
  "ship_date": "2026-12-08",
  "sender": {"name": "Warehouse", "street1": "100 Commerce Dr", "city": "Columbus", "state": "OH", "postal_code": "43215", "country": "US", "phone": "5555550100"},
  "recipient": {"name": "Jane Doe", "street1": "1 Market St", "city": "San Francisco", "state": "CA", "postal_code": "94105", "country": "US", "phone": "5555550101"},
  "packaging": "your_packaging", "dim_units": "IN", "weight_units": "LB", "currency": "USD",
  "packages": [{"weight": 4.2, "length": 11, "width": 8.5, "height": 5, "value": 25}]
}}
```

**Rate response:** `rates[]` with `service_name`, `service_type` (the `service` for `/ship`), `total_cost` (a **string**:
parse as decimal), `currency`, and sometimes `transit_days` and `estimated_date`. Rates are quotes; compare only within
one currency. Sort with the query parameters `sort_by=total_cost` and `order=asc`.

**Ship response:** `shipment` with `id` (Zenkraft), `tracking_number`, `costs` (numbers, e.g. `net_charge`), `packages[]`
(each with `tracking_number` and `label`) and `shipping_documents[]`. Store all of it at once (`labels.md`).

- International shipments need `customs_items` (`customs.md`).
- `references[0].value` is how you find the shipment after a timeout. Make it unique.
- **Batch:** an array of `{"shipment": {...}}` objects returns results in the same order, each a success or an `error`.
  An array with one item fails as a whole instead.

## Shipment lookup

`GET /shipments` with query parameters `tracking_number`, `type` (`outbound` or `return`), `page` and `page_size` (at most
100). It returns `{"shipments": [...]}`, newest first; a page shorter than `page_size` is the last. `tracking_number` is a
**substring** search over tracking and reference numbers. Items have `id`, `tracking_number`, `reference_number`,
`carrier`, `status`, `created`, `is_return`. `GET /shipments/{id}` adds `shipping_account_id`, `estimated_delivery` and
`checkpoints`. Not finding a reference is **not proof** that the shipment doesn't exist (`retries.md`).

## Track

`POST /track` with `{"track": {"shipping_account": "...", "tracking_number": "...", "webhooks": false}}`, or
`reference_number` (some carriers also need `ship_date`).

- `webhooks` defaults to **true** and subscribes the shipment. Send false for a one-off check.
- `refresh` defaults to false (may return a recent cached result). True forces a carrier call.
- Batch arrays leave failed items out: match by `tracking_number`, not position.
- Prefer webhooks. If polling, do it every few hours and stop at `DELIVERED` or `SHIPMENT_VOIDED`.

Response: `status` (carrier text), `tracking_stage`, `delivered`, `estimated_delivery`, `delivery_date`, `checkpoints[]`.
Branch on `tracking_stage`: `CREATION_PENDING`, `CREATED`, `PICKED_UP`, `IN_TRANSIT`, `OUT_FOR_DELIVERY`,
`DRIVER_ASSIGNED`, `CHECKED_IN`, `DELIVERED`, `SHIPMENT_VOIDED`, `EXCEPTION`.

Test numbers with canned results: `TEST100000001` created, `TEST100000002` picked up, `TEST100000003` in transit,
`TEST100000004` out for delivery, `TEST100000005` delivered, `TEST100000006` exception.

**Your own events:** `PUT /track`, not wrapped, with `shipping_account`, `tracking_number` and `checkpoints[]` (`status` and
`time` required; also `description`, `status_code`, `tracking_stage`, `pod`, `location`). Fires your webhooks.

## Other operations

- **Cancel:** `{"cancel": {"shipping_account": "...", "tracking_number": "..."}}`. 200 means the carrier accepted. Many
  carriers refuse after pickup or manifesting.
- **Trade documents:** `PATCH /ship`, not wrapped, with `shipping_account` and `documents[]` (`document` in base64,
  `document_type`). Without `tracking_number` it returns ids to use soon as `shipment.documents[].id`. With one, the
  documents go to the carrier. Types: `document_fields` meta.
- **Pickup:** `shipping_account`, `location` (with `location_type`, `phone`), `time` (`date`, `ready_time`, `close_time`),
  `shipments`, units. Returns `confirmation_number`. Extra fields: `pickup_custom_fields` meta.
- **Manifest:** `shipping_account` and `tracking_numbers[]`. On `carrier_large_manifest` it is still being built: take the
  `manifest_id` from `error.detail` and poll `GET /manifest/{id}` with growing delays. Don't post again.
- **Returns:** create a location and a return method, then `POST /returns` (draft) and `POST /returns/confirm` (labels).
  `PATCH` with `shipment.status` `SHIPMENT_VOIDED` voids it. For a single return label, use `/ship` with
  `"type": "return"`.
- **Locations:** `type` is `dc`, `store` or `drop_off`; also address, `timezone`, `cutoff_hours`, `cutoff_minutes`. No delete.
- **Address validation:** `{"validate": {"address": {...}}}` returns `address` and `fixed`. If `fixed` is true, confirm the
  correction. It isn't a carrier check.
- **Support traces:** `"debug": true` stores the full request with personal data. Use it only to reproduce an issue.
