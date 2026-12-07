# Gotchas

Common causes of failed or surprising Zenkraft calls, grouped by topic. Customs: `customs.md`. Labels and
documents: `labels.md`.

## Contents
- Units · Addresses · References · Customs (short) · Services and special services · Labels (short) ·
  Dates · Test mode · Auth and environment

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
- `/ship` requires `name`, `street1`, `city`, `country` and `phone` on sender and recipient (some documentation
  lists phone as optional; the API requires it on `/ship`). `/rate` only requires `country` (plus any carrier
  `address_fields`), but rates are more accurate with a full address.
- Phone: digits with an optional leading `+` and country code are safest; carriers differ on extensions and
  formatting (`invalid_phone_number`).
- Use `state` codes where the country has them (`CA`, `NY`, `ON`). Carriers often reject full state names
  for the US and Canada.
- `postal_code` must be in the country's format (keep leading zeros, so store it as a string). Max 15 characters.
  Countries without postal codes: omit it rather than sending a placeholder like `00000`, unless the carrier's
  meta says otherwise.
- Length limits: `name`, `company`, `phone`, `state`: 35. `street1`/`street2`/`street3`, `city`: 50.
  `email`: 100. Carriers can be stricter: check `maxlength` in meta. Split long street lines across
  `street1`–`street3`; never silently cut a name, house number or unit. If it doesn't fit, ask the user.
- Non-Latin characters (e.g. Cyrillic, CJK) are accepted by the API, but many carriers and labels need Latin
  script. Check the carrier's requirements; don't transliterate silently.
- Set `residential: true` for home deliveries. Carriers price and route these differently.
- Extra address fields such as `tax_id` / `eori_number` exist only when the carrier's `address_fields` meta
  lists them.
- When in doubt, call `/validate_address` first and confirm a corrected (`fixed: true`) address with the user.

## References
- `references` is an array of `{type, value}`. `type` must be a slug from the carrier's `references` meta
  (e.g. `reference_1` for some carriers). Zenkraft doesn't reject an unknown type such as `"PO"`: it silently
  replaces it with the carrier's first reference type, so the value can end up in the wrong carrier field.
  Check types against meta.
- Mind each reference's `maxlength`. It's often short, so long order IDs get rejected.
- The **first** reference becomes the shipment's reference number in Zenkraft. Make it unique per `/ship`
  call (and per environment): it's what `/shipments` search, tracking by reference and reconciliation after a
  timeout rely on (`retries.md`).
- Delivery instructions are usually a carrier custom field or an order-note reference, not a free-form
  `notes` field. Check meta.

## Customs (short; details in `customs.md`)
- When sender and recipient countries differ, send `customs_items` plus the carrier's `customs` fields.
- Use specific item descriptions, real HS codes and origin countries from the user's product data. Never invent
  them.

## Services, packaging and special services
- Always send **slugs** from the carrier's meta (`ups_ground`), not carrier codes (`03`) or display names.
- If `service_type_in_rate` is true, `/rate` needs a `service`.
- `packaging: "your_packaging"` (your own box) is the usual default, but check the carrier's `packaging_types`.
- Special services with nested `fields` (e.g. COD amount and funds type) need those fields filled at their
  `node`. Adding the slug alone fails validation.

## Labels (short; details in `labels.md`)
- `label_type` and `label_size` must be one of the carrier's `label_types` entries, copied exactly (case differs
  between carriers).
- Labels and documents are URLs unless you send `include_base64_label: true`. Store them as soon as you get them.

## Dates and times
- `ship_date` is `YYYY-MM-DD` and can't be in the past (`ship_date_past`). After the daily carrier cutoff,
  ship the next business day.
- Checkpoint `time` values are the carrier's local time with an offset. Compare them as timestamps, not strings.

## Test mode
- `"test": true` sends the call to the carrier's test system. If you omit it, the shipping account's test
  setting applies, so set it explicitly in both test and live code paths, from one config value that callers
  can't override per request.
- Check the carrier's `has_test_server` meta first. Zenkraft doesn't block test calls for carriers without a
  test server, and the carrier integration may then reach production. Confirm with Zenkraft support before
  creating test shipments for such a carrier.
- Test mode isn't an isolated sandbox: test shipments are stored in your account and listed in `/shipments`
  without a test flag, and `debug` traces are stored too.
- Carrier test systems are often limited (some services, lanes or label sizes are missing) and can be slower
  or flakier than production. Some integrations return placeholder rates of `0.00`.
- `TEST100000001`–`TEST100000006` are fixed tracking numbers that return canned tracking results for each stage
  (endpoints.md). They're useful for building webhook and UI logic.
- Test shipments appear in `GET /shipments` alongside live ones.

## Auth and environment
- The header is `zkkey`. `Authorization: Bearer` doesn't work (some documentation prose says "bearer token";
  the examples and the API use `zkkey`).
- US and EU accounts use different hosts (`api.zenkraft.com` / `api.eu.zenkraft.com`). A valid key on the
  wrong host gets `wrong_api_key`.
- Keep the key server-side only. It also signs your webhooks.
