# Carriers and the meta API

Zenkraft supports a large and changing set of carriers. Each one has its own services, packaging, special
services, extra fields and label formats. **Do not hardcode these and do not guess them.** Read them from the
meta API. It is the same source Zenkraft uses to validate your requests, and it's served with
cache headers, so caching it on your side (e.g. for a day) is fine.

These endpoints need the `zkkey` header and are documented here rather than in `openapi.yaml`.

| Request | Returns |
|---|---|
| `GET /meta/carriers` | Object mapping every carrier slug to its display name |
| `GET /meta/carriers?fields=display_name,description` | Array of objects with `slug` plus the chosen fields |
| `GET /meta/carriers?carriers=ups_rest,my_dhl_express` | Array of full meta for the listed carriers (slug in `slug`) |
| `GET /meta/carrier/{slug}` | Full meta for one carrier (slug in `name`) |
| `GET /meta/carrier/{slug}/{field}` | One section, e.g. `/meta/carrier/ups_rest/service_types` |

An unknown slug or field returns HTTP 404 with `{"error": {"message": "..."}}` (no `code`).

The slug of a carrier is its `name`, e.g. `ups_rest`, `fedex_v2`, `my_dhl_express`. Some carriers have
several integrations (e.g. a newer API version). When the user names a carrier, list the candidates with
`?fields=display_name,description` and let the user pick the one their shipping account uses. A
shipping account already fixes the carrier: `GET /shippingaccount` shows it.

## Top-level fields

| Field | Meaning |
|---|---|
| `name`, `display_name`, `description` | Slug and labels |
| `multi_package` | `false` means only one package per shipment |
| `customs_items_required` | International shipments must include `customs_items` |
| `service_type_in_rate` | Rating requires a `service` |
| `packaging_level` | Whether packaging applies per shipment or per package |
| `has_test_server` | Informational: whether the carrier offers a test environment |
| `deprecated_by` | If set, a newer integration replaces this one. Prefer the newer one |
| `auth` | Fields for `POST /shippingaccount` → `auth` (credentials) |
| `service_types` | Values for `shipment.service` |
| `packaging_types` | Values for `shipment.packaging` (or per package), with `required_dimensions` / `required_weight` |
| `special_services` | Values for `shipment.special_services[]`. Some have nested `fields` |
| `package_special_services` | Same, per package |
| `custom_fields` | Extra carrier fields (see "Fields" below) |
| `billing_fields` | Who pays (e.g. `shipping_payment_type`, `billing_account_number`) |
| `customs` | Customs fields (for `customs_items[]` or the shipment) |
| `references` | Allowed `references[].type` values and their max lengths |
| `notifications` | Allowed `notifications[]` types and their fields |
| `address_fields` | Extra fields allowed on both `sender` and `recipient` (e.g. `tax_id`) |
| `document_fields` | Trade document types accepted |
| `label_types` | Allowed `label_type` values, each with its allowed `label_size` values |
| `pickup_service_types`, `pickup_custom_fields` | For `/pickup` |
| `rate.fields` | Which fields the rate response may contain |

## Value lists

`service_types`, `packaging_types`, `special_services` and similar lists contain `{code, name, slug}`.
**Send the `slug`.** `code` is the carrier's native code, which Zenkraft maps to for you. `name` is for display.

```json
"service_types": [
  {"code": "03", "name": "UPS Ground", "slug": "ups_ground"},
  {"code": "01", "name": "UPS Next Day Air", "slug": "ups_next_day_air"}
]
```

## Fields

`custom_fields`, `billing_fields`, `customs`, `address_fields`, `pickup_custom_fields` and the nested
`fields` of special services are field definitions:

| Key | Meaning |
|---|---|
| `slug` | The JSON key to send |
| `node` | Where the key goes (table below) |
| `type` | `text`, `integer`, `decimal`, `boolean`, `date`, `collection` (pick a `collection[].slug`), `array` |
| `required` | Required. If the field also has `dependency`, see Dependencies below |
| `minlength`, `maxlength`, `minimum` | Limits. Respect them even where Zenkraft doesn't check them: the carrier will |
| `dependency` | A **list** of conditions that can make the field required (below) |

Where each `node` goes in the `/rate` or `/ship` body:

| `node` | JSON location |
|---|---|
| `shipment` | `shipment.<slug>` |
| `package` | `shipment.packages[i].<slug>` |
| `customs_item` | `shipment.customs_items[i].<slug>` |
| `sender` / `recipient` | `shipment.sender.<slug>` / `shipment.recipient.<slug>` (also every `address_fields` entry) |
| `document` | `shipment.documents[i].<slug>` |
| `notification` | inside a `shipment.notifications[]` entry |

### Dependencies

`dependency` is always a list of flat condition objects. Two real examples from `ups_rest` custom fields:

```json
{"slug": "sub_classification", "dependency": [
  {"node": "shipment", "related_slug": "service", "conditions_type": "anyOf", "conditions_values": ["ups_surepost_lt_1lb", "ups_surepost"]}]}
{"slug": "handling_quantity", "dependency": [
  {"node": "shipment", "related_slug": "service", "conditions_type": "equals", "conditions_value": "ups_ground_freight_pricing"}]}
```

| Key | Meaning |
|---|---|
| `node` | Which object the related field is looked up in (and where this field must then be): `shipment`, `package`, `customs_item`, `sender`, `recipient` |
| `related_slug` | The other field whose value is tested (absent for `is_international`) |
| `conditions_type` | `equals` (`conditions_value`), `not_equals` (`conditions_value`), `anyOf` (value is one of `conditions_values`), `is_international` (`conditions_value` compared with whether sender and recipient countries differ) |
| `required` | Optional; `true` makes the field required whenever this condition matches |

How Zenkraft applies them on `/ship` (not on `/rate`):

- Each entry is checked on its own: **any** matching entry makes the field required (OR, not AND).
- An entry only matches when the related field is **present** in that object. If it's absent, nothing is
  required, even for `not_equals`.
- Values are compared exactly, including type (`"1"` is not `1`, `"Third_Party"` is not `"third_party"`).
  Use `anyOf` values as a list (`conditions_values`); match the slugs exactly.
- `is_international` entries in current meta carry an empty `conditions_value` and don't trigger; treat them as a
  hint that the field matters for international shipments.
- For `package` and `customs_item` nodes, each package or item is checked separately.
- Zenkraft enforces dependencies for `custom_fields`, `billing_fields` and `customs`. A missing field fails with
  `schema_field_required` (or `api_exception` "Field X is required for international shipping." for
  `is_international`).
- Zenkraft doesn't enforce every listed dependency (e.g. on special-service fields, or on fields marked
  `required: false` without `required: true` in the matching entry). The carrier may still need the field, so fill
  it when its condition matches.

`templates/python/meta_check.py` evaluates a payload against a meta response with these rules and reports
missing fields and invalid values offline. Passing it means "consistent with this meta"; it can't tell you about
account permissions, service availability on a lane, or carrier business rules.

### Example: UPS REST (`ups_rest`), abridged

```json
{
  "name": "ups_rest", "display_name": "UPS REST", "multi_package": true, "has_test_server": true,
  "label_types": [
    {"type": "ZPL", "sizes": ["4X6", "4X8"]},
    {"type": "PDF", "sizes": []},
    {"type": "PNG", "sizes": []}
  ],
  "special_services": [
    {"code": "SaturdayDeliveryIndicator", "name": "SaturdayDelivery", "slug": "saturday_delivery"},
    {"code": "COD", "name": "COD", "slug": "cod", "fields": [
      {"name": "COD Funds Code", "node": "shipment", "required": true, "slug": "cod_funds_code",
       "type": "collection", "collection": [{"code": "1", "name": "Cash", "slug": "cash"}]},
      {"name": "COD Amount", "node": "shipment", "required": true, "slug": "cod_amount", "type": "decimal"}
    ]}
  ],
  "billing_fields": [
    {"name": "Shipping Payment Type", "node": "shipment", "slug": "shipping_payment_type", "type": "collection",
     "collection": [{"code": "S", "name": "Shipper", "slug": "shipper"},
                    {"code": "R", "name": "Recipient", "slug": "recipient"},
                    {"code": "T", "name": "Third Party / Other", "slug": "third_party"}]},
    {"name": "Billing Account Number", "node": "shipment", "slug": "billing_account_number", "type": "text",
     "maxlength": 12, "dependency": [
       {"conditions_type": "equals", "node": "shipment", "related_slug": "shipping_payment_type", "conditions_value": "third_party"},
       {"conditions_type": "equals", "node": "shipment", "related_slug": "shipping_payment_type", "conditions_value": "recipient"}]}
  ],
  "customs": [
    {"name": "Description", "node": "customs_item", "required": true, "slug": "description", "type": "text", "maxlength": 105},
    {"name": "Manufacture Country Code", "node": "customs_item", "required": true, "slug": "manufacture_country_code",
     "type": "text", "minlength": 2, "maxlength": 2}
  ],
  "references": [{"code": "TN", "name": "Reference 1", "slug": "reference_1"}]
}
```

From this meta, a UPS shipment paid by a third party with COD and Saturday delivery becomes:

```json
{"shipment": {
  "shipping_account": "...", "service": "ups_ground", "label_type": "ZPL", "label_size": "4X6",
  "special_services": ["saturday_delivery", "cod"],
  "cod_funds_code": "cash", "cod_amount": 120.0,
  "shipping_payment_type": "third_party", "billing_account_number": "A1B2C3",
  "references": [{"type": "reference_1", "value": "ORDER-10042-1"}],
  "...": "sender, recipient, packages, units as usual"
}}
```

## Building carrier-specific requests (procedure)

1. Get the carrier slug from the shipping account, then fetch `/meta/carrier/{slug}` once and cache it.
2. Pick `service` from `service_types[].slug` (or from a `/rate` result's `service_type`).
3. Pick `packaging` from `packaging_types[].slug`. Include dimensions when `required_dimensions` is true.
4. For each chosen special service, add its slug and fill its nested `fields` at their `node`.
5. Walk `custom_fields`, `billing_fields`, `customs` and `address_fields`. Add every `required` field whose
   `dependency` (if any) matches what you are sending. Respect `maxlength`.
6. For international shipments, fill `customs_items` (and the `customs` fields with node `shipment`).
7. Choose `label_type`/`label_size` from `label_types`.
8. Send `/rate` first if you need a price. Then `/ship`.

When you generate code, generate this walk over live meta (or a cached copy) rather than a hardcoded field
list. A hardcoded list breaks when Zenkraft or the carrier adds a field.

If you can't fetch meta (no network or no key), tell the user which meta sections to check and write code that
reads them. Do not invent service slugs or field names.

## Identifiers: don't mix them up

| Term | Example | Where it comes from |
|---|---|---|
| Carrier display name | "UPS REST" | meta `display_name`; for people only |
| Zenkraft carrier slug | `ups_rest` | meta `name`; also the shipping account's `carrier` |
| Zenkraft service slug | `ups_ground` | meta `service_types[].slug`; the value for `service` |
| Native carrier code | `03` | meta `service_types[].code`; never send it as `service` |

- One brand can have several integrations (e.g. a legacy and a REST one). Use the carrier slug of the
  **shipping account** you ship with (`GET /shippingaccount`), not a guess from the brand name.
- If meta has `deprecated_by`, a newer integration exists. Tell the user; switching needs a new shipping account
  and new meta, so never migrate silently.

## Caching meta

- Cache per region host and carrier slug, with a TTL (e.g. a few hours to a day). Meta is the same for all
  accounts on a carrier, except where a shipping account's settings limit services.
- Refresh after a `schema_validation_error` or `schema_field_required` that mentions a carrier field, and on a
  schedule; keep the time you fetched it next to the data.
- Meta contains no credentials, but don't cache shipping-account `auth` alongside it.
- Snapshots in `fixtures/meta/` are for offline work and tests only: each says when it was generated. Never treat
  them as current; fetch live meta before generating production payloads.
