# Gotchas

## Units and money
- `weight_units` is `LB` or `KG`, `dim_units` is `IN` or `CM`: **uppercase**, required on rate and ship, and applied to
  every package and customs item. `"kg"` fails validation. Don't pre-convert; Zenkraft does.
- `weight` is a number per package. Put the longest side in `length`. Some packaging needs dimensions
  (`required_dimensions`). With `multi_package: false`, send one package per shipment.
- Rate `total_cost` is a string; `costs.*` on ship are numbers. Use decimals and set `currency`.

## Addresses
- `/ship` needs `name`, `street1`, `city`, `country` and `phone` on both sides (some docs call phone optional; it isn't).
  `/rate` needs only `country`.
- `country` is ISO alpha-2. `state` is a code (`CA`, not "California"). `postal_code` is a string that keeps leading
  zeros; omit it for countries without one.
- Limits: `name`, `company`, `phone`, `state` 35; streets and `city` 50; `email` 100; `postal_code` 15. Carriers can be
  stricter. Split long lines over `street1` to `street3`; never cut silently.
- Many carriers need Latin script. Don't transliterate silently.
- Set `residential: true` for home deliveries. Phone: digits with an optional leading + and country code.
- `tax_id` and similar fields exist only if the carrier's `address_fields` list them.
- `/validate_address` helps; confirm corrections with the user.

## References
- `references[]` holds `type` and `value`. An unknown `type` isn't rejected: Zenkraft silently uses the carrier's first
  type. Take it from the `references` meta and respect `maxlength`.
- The first reference is the shipment's reference number, used for lookups. Make it unique per call and environment.
- Delivery instructions are a carrier custom field, not a `notes` field.

## Services
- Send slugs (`ups_ground`), not carrier codes (`03`) or display names. With `service_type_in_rate`, `/rate` needs a
  `service`. `your_packaging` is the usual default; check `packaging_types`.
- Special services with nested `fields` (e.g. COD) need those fields too.

## Dates and test mode
- `ship_date` is `YYYY-MM-DD` and not in the past. Checkpoint times are local with an offset.
- Carrier test systems are often limited, slower, and may return `0.00` rates.
- A valid key on the wrong region's host gives `wrong_api_key`.
