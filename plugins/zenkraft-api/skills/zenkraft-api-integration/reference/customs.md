# International shipments and customs

What the Zenkraft API needs for cross-border shipments, and where carrier- and country-specific rules come in.
This is about API fields, not legal advice: customs rules change and depend on the countries, goods and parties.

## Contents
- When customs data is needed
- Universal fields
- Carrier-specific customs fields
- Values, currency and weights
- Parties, tax IDs and duties
- Documents and paperless trade
- Rules for generated code and answers

## When customs data is needed

A shipment is international when sender and recipient countries differ. Then:

- send `customs_items` (one entry per distinct product line), and
- fill the carrier's required `customs` fields. `customs_items_required: true` in the carrier meta means items are
  mandatory for that carrier on international shipments.

Some lanes that cross a border inside one customs union, or between a country and its territories, still need
customs data for some carriers. Follow the carrier meta and the carrier's error messages, not assumptions.

## Universal fields

Every customs item (`shipment.customs_items[]`) has these generic fields:

| Field | Type | Notes |
|---|---|---|
| `description` | string | Specific: "Men's cotton T-shirt", not "goods", "gift" or "sample" |
| `quantity` | integer | Units of this product in the shipment |
| `value` | number | Declared value, in the shipment `currency`. Check the carrier meta whether it's per unit or line total |
| `weight` | number | In the shipment `weight_units` |

## Carrier-specific customs fields

Everything else comes from the carrier's `customs` meta section, each with a `node`:

- `node: customs_item` fields go on each item, e.g. an HS/tariff code or the manufacture/origin country
  (UPS uses `manufacture_country_code`).
- `node: shipment` fields go on the shipment, e.g. terms of trade/Incoterms, reason for export, importer type,
  "documents only" flags.
- `dependency` rules can make fields required: e.g. for UPS, a third-party importer requires "sold to" details
  (`carriers-and-meta.md`, dependencies). Zenkraft enforces some of these; the carrier enforces the rest.
- Allowed values are **slugs** from the field's `collection` (e.g. a terms-of-trade list). Don't send native
  carrier codes or free text where a collection exists.

Field names and slugs differ per carrier: read them from meta, never from memory or another carrier.

## Values, currency and weights

- Set `currency` explicitly; declared values use it. Use a decimal type for money.
- Item values should add up to the goods value you declare; carriers may check totals against package values.
- Item weights in `weight_units`; their sum shouldn't exceed the package weights.
- Don't round values to zero or understate them; that's a customs offence in most countries.

## Parties, tax IDs and duties

- Exporter/importer tax identifiers (EORI, VAT, tax ID) are **address fields** when the carrier supports them:
  look for them in the carrier's `address_fields` meta (e.g. `tax_id`, `eori_number`) and send them on `sender`
  / `recipient`. `tax_id` is at most 35 characters.
- Who pays duties and taxes (and the account to bill) is a carrier field in `billing_fields` or `customs` meta.
- Importer of record, "sold to" and third-party details: carrier `customs` fields with `node: shipment`.

## Documents and paperless trade

- Commercial invoices and other customs documents come back in `shipping_documents` (a URL by default, base64
  with `include_base64_label: true`). Store them with the label; print them if the carrier needs paper copies.
- Paperless trade (carrier-dependent): upload your own invoice first with `PATCH /ship` (no `tracking_number`),
  then reference the returned ids in `shipment.documents[].id` on `/ship`. Accepted document types are in the
  carrier's `document_fields` meta (`endpoints.md`, Trade documents).

## Rules for generated code and answers

- Map customs data from the user's own product catalogue and order data. **Never invent** HS codes, origin
  countries, declared values, tax IDs, EORI numbers or declarations, and don't "fill in something plausible" to
  get past validation. If data is missing, say which field is needed and where it comes from.
- Don't state current legal requirements (thresholds, prohibited goods, licences, de-minimis values) as facts
  from this skill. Separate "what the API field is" from "what the law requires", and point to the carrier or a
  customs broker for the latter.
- Check the carrier meta for each carrier you support; customs requirements differ by carrier and lane.
