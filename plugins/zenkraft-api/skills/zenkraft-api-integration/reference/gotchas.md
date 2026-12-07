# Gotchas

Common causes of failed or surprising Zenkraft calls, grouped by topic.

## Units
- `weight_units` is `LB` or `KG`, and `dim_units` is `IN` or `CM`. They're **uppercase** and case-sensitive: `"kg"` fails validation.
  Both are required on rate/ship and apply to every package and customs item in the request.
- Send units in what your data is in. Zenkraft converts to each carrier's units itself, so don't pre-convert.
- `weight` is per package (and per customs item line). Numbers, not strings.
- Put the longest side in `length`. Some packaging types require dimensions (`required_dimensions` in meta).
- Respect `multi_package: false` carriers: one package per shipment.
- Money: rate `total_cost` is a string. `costs.*` in the ship response are numbers. Set `currency` explicitly.

## Addresses
- `country` is an ISO 3166-1 alpha-2 code (`US`, `GB`, `DE`), never a name.
- `/ship` requires `name`, `street1`, `city`, `country` and `phone` on sender and recipient. `/rate` only requires
  `country`, but rates are more accurate with a full address.
- Use `state` codes where the country has them (`CA`, `NY`, `ON`). Carriers often reject full state names
  for the US and Canada.
- `postal_code` must be in the country's format (keep leading zeros, so store it as a string). Max 15 characters.
- Length limits: `name`, `company`, `phone`, `state`: 35. `street1`/`street2`/`street3`, `city`: 50.
  `email`: 100. Carriers can be stricter: check `maxlength` in meta, and split long street lines.
- Set `residential: true` for home deliveries. Carriers price and route these differently.
- Extra address fields such as `tax_id` / `eori_number` exist only when the carrier's `address_fields` meta
  lists them.
- When in doubt, call `/validate_address` first and confirm a corrected (`fixed: true`) address with the user.

## References
- `references` is an array of `{type, value}`. `type` must be a slug from the carrier's `references` meta
  (e.g. `reference_1`). Generic names like `"PO"` are rejected.
- Mind each reference's `maxlength`. It's often short, so long order IDs get rejected.
- The **first** reference becomes the shipment's reference number in Zenkraft. Make it unique per parcel:
  it's what `/shipments` search, tracking by reference and the duplicate-safe retry rely on.
- Delivery instructions are usually a carrier custom field or an order-note reference, not a free-form
  `notes` field. Check meta.

## Customs and international
- When sender and recipient countries differ, send `customs_items`: each with `description`, `quantity`,
  `value`, `weight`, plus the carrier's required `customs` fields (often HS code, country of manufacture).
  `customs_items_required: true` in meta means they're mandatory for that carrier.
- Some customs fields live on the shipment (node `shipment`, e.g. importer details, `documents_only`), not on
  the items. Their `dependency` rules can make them required (e.g. a third-party importer needs "sold to"
  details).
- Use specific descriptions ("Men's cotton T-shirt"), not "goods" or "gift". Carriers and customs reject vague
  descriptions.
- Customs documents (e.g. commercial invoice) come back in `shipping_documents` as base64. Store and print them
  with the label. For paperless trade, upload documents first with `PATCH /ship` (see endpoints.md).

## Services, packaging and special services
- Always send **slugs** from the carrier's meta (`ups_ground`), not carrier codes (`03`) or display names.
- If `service_type_in_rate` is true, `/rate` needs a `service`.
- `packaging: "your_packaging"` (your own box) is the usual default, but check the carrier's `packaging_types`.
- Special services with nested `fields` (e.g. COD amount and funds type) need those fields filled at their
  `node`. Adding the slug alone fails validation.

## Labels
- `label_type` and `label_size` must be one of the carrier's `label_types` entries. Sizes are carrier-specific
  strings, and case can differ between carriers (`4X6` on one, `4x6` on another), so copy them from meta
  exactly.
- Ask for the format you print. Request `ZPL` (or `EPL`) directly for thermal printers instead of converting
  a PDF yourself. If you need a rotated or different-size label, check whether the carrier offers that size
  in `label_types` first.
- `include_base64_label: true` returns label bytes inline. Otherwise you get a URL: download and store it at once.
- Multi-package: each package has its own label and tracking number. The master tracking number is
  `shipment.tracking_number`. `combined_labels: true` merges labels where supported.
- base64 ZPL decodes to text printer commands. Send it to the printer raw, don't render it.

## Dates and times
- `ship_date` is `YYYY-MM-DD` and can't be in the past (`ship_date_past`). After the daily carrier cutoff,
  ship the next business day.
- Checkpoint `time` values are the carrier's local time with an offset. Compare them as timestamps, not strings.

## Test mode
- `"test": true` sends the call to the carrier's test system. If you omit it, the shipping account's test
  setting applies, so set it explicitly in both test and live code paths.
- Carrier test systems are often limited (some services, lanes or label sizes are missing) and can be slower
  or flakier than production.
- `TEST100000001`–`TEST100000006` are fixed tracking numbers that return canned tracking results for each stage
  (endpoints.md). They're useful for building webhook and UI logic.
- Test shipments appear in `GET /shipments` alongside live ones.

## Auth and environment
- The header is `zkkey`. `Authorization: Bearer` doesn't work.
- US and EU accounts use different hosts (`api.zenkraft.com` / `api.eu.zenkraft.com`). A valid key on the
  wrong host gets `wrong_api_key`.
- Keep the key server-side only. It also signs your webhooks.
