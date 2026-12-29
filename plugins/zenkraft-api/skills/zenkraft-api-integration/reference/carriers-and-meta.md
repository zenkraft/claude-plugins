# Carriers and the meta API

Each carrier has its own services, packaging, extra fields and label formats. **Don't hardcode or guess them**: read the
meta API, which Zenkraft also uses to validate requests. It isn't in `openapi.yaml`.

| Request | Returns |
|---|---|
| `GET /meta/carriers` | Every carrier slug with its display name |
| `GET /meta/carriers?fields=display_name,description` | Array with `slug` and those fields |
| `GET /meta/carriers?carriers=a,b` | Full meta for the listed carriers |
| `GET /meta/carrier/{slug}` | Full meta for one carrier |
| `GET /meta/carrier/{slug}/{field}` | One section, e.g. `service_types` |

An unknown slug or field returns 404. One brand can have several integrations (e.g. `ups_rest` and a legacy one): use the
carrier of the **shipping account**, not a guess from the brand name.

## Top-level fields

| Field | Meaning |
|---|---|
| `multi_package` | false: one package per shipment |
| `customs_items_required` | International shipments need `customs_items` |
| `service_type_in_rate` | Rating needs a `service` |
| `has_test_server` | Whether the carrier has a test environment |
| `deprecated_by` | A newer integration exists. Tell the user; switching needs a new shipping account |
| `auth` | Credential fields for `POST /shippingaccount` |
| `service_types`, `packaging_types` | Values for `service` and `packaging` (with `required_dimensions`, `required_weight`) |
| `special_services`, `package_special_services` | Values per shipment or package; some have nested `fields` |
| `custom_fields`, `billing_fields`, `customs`, `address_fields` | Carrier field definitions (below) |
| `references`, `notifications`, `document_fields` | Allowed types and limits |
| `label_types` | Allowed `label_type` values with their sizes |
| `pickup_service_types`, `pickup_custom_fields`, `rate.fields` | Pickup fields; rate response fields |

Lists hold `code`, `name` and `slug`. **Send the `slug`**, e.g. `ups_ground`, never the native `code` (`03`) or the name.

## Field definitions

`slug` is the JSON key to send. `type` is `text`, `integer`, `decimal`, `boolean`, `date`, `array` or `collection` (send a
`collection[].slug`). Respect `required`, `minlength`, `maxlength` and `minimum`. `node` says where the key goes:

| `node` | Location |
|---|---|
| `shipment` | `shipment` |
| `package` | `shipment.packages[i]` |
| `customs_item` | `shipment.customs_items[i]` |
| `sender`, `recipient` | `shipment.sender`, `shipment.recipient` (all `address_fields` go on both) |
| `document`, `notification` | `shipment.documents[i]`, `shipment.notifications[i]` |

## Dependencies

`dependency` is a list of conditions that make a field required. From `ups_rest`:

```json
{"slug": "billing_account_number", "node": "shipment", "type": "text", "maxlength": 12, "dependency": [
  {"node": "shipment", "related_slug": "shipping_payment_type", "conditions_type": "equals", "conditions_value": "third_party"},
  {"node": "shipment", "related_slug": "shipping_payment_type", "conditions_type": "equals", "conditions_value": "recipient"}]}
```

- `conditions_type`: `equals`, `not_equals` (with `conditions_value`), `anyOf` (with `conditions_values`) or
  `is_international`.
- **Any** matching entry makes the field required. If the related field is absent, nothing is required, even for
  `not_equals`. Values match exactly, including type.
- Checked on `/ship`, not `/rate`, and per package or customs item for those nodes.
- Zenkraft enforces them for `custom_fields`, `billing_fields` and `customs` (`schema_field_required`), but not every one.
  Fill the field whenever its condition matches; the carrier may need it.
- `is_international` entries currently don't trigger. Treat them as a hint.

Example, a third-party payer with COD on UPS: `special_services` `["cod"]`, plus on `shipment` the nested fields
`cod_funds_code` `cash` and `cod_amount` `120.0`, `shipping_payment_type` `third_party` and `billing_account_number`.

## Building a request

1. Take the carrier from the shipping account; fetch and cache its meta.
2. Pick `service` (or use a rate's `service_type`), `packaging` and `label_type` / `label_size` from meta.
3. Add special services with their nested `fields`.
4. Walk `custom_fields`, `billing_fields`, `customs` and `address_fields`: add each required field, and each whose
   dependency matches, at its `node`.
5. International: add `customs_items` (`customs.md`).

Generate this walk over live meta, not a hardcoded field list. Without meta, tell the user which sections to check.

Cache meta per host and carrier for hours up to a day, and refresh it after a schema error on a carrier field. Never treat
an old or example meta as current.
