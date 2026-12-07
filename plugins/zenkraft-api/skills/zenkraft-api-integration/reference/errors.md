# Zenkraft API errors

## Shape

Every error body has the same envelope:

```json
{"error": {"code": "schema_validation_error", "message": "human-readable text", "detail": "extra info or null"}}
```

- `code`: stable machine code. **Branch on this.** It can be `null` for a few low-level request errors
  (invalid JSON, plain HTTP instead of HTTPS). Treat a `null` code as "fix the request".
- `message`: readable text, often prefixed with the carrier name for carrier errors (e.g. `"UPS REST API: ..."`).
  Safe to show to an operator. Carrier messages can be technical, so keep them out of end-customer UIs.
- `detail`: extra context: the raw validation error, a carrier's original message, or an ID
  (e.g. a `manifest_id`). Log it and don't show it to end users.

Also log the `X-Request-ID` response header with every error. Support needs it.

## HTTP status codes

**The HTTP status does not tell you whether to retry.** Almost every handled error, including carrier
timeouts and carrier outages, is returned as **HTTP 400**. Decide on `error.code`:

| Status | When |
|---|---|
| 200 | Success. For a **batch** request (JSON array body), each array item can still be `{"error": {...}}` |
| 400 | Every handled error: validation, auth, carrier rejections **and** carrier timeouts/outages |
| 404 | Unknown carrier slug or field on `/meta/...` (body has `message` only) |
| 504 | `request_timeout`: Zenkraft stopped processing after its 150-second request limit |
| other 5xx / no response | Network or infrastructure failure. The outcome is unknown, so treat it like a timeout |

## Error codes and what to do

**Fix the request** (retrying unchanged will fail again):

| Code | Meaning |
|---|---|
| `missing_api_key` | No `zkkey` header |
| `wrong_api_key` | Key not recognised. Check the key and that you're calling the right region host |
| `email_not_confirmed` | Zenkraft account email not confirmed yet |
| `schema_validation_error` | Body failed validation. `message` names the field and object |
| `schema_field_required` | A carrier field is required by another field's value (see the example below) |
| `shipping_account_not_found` | `shipping_account` ID doesn't exist or isn't yours |
| `shipping_account_wrong_carrier` | `carrier` in the body doesn't match the shipping account's carrier |
| `ship_date_past`, `ship_start_date_past`, `ship_end_date_past` | Date in the past |
| `invalid_phone_number` | Phone number rejected |
| `carrier_exception` | The carrier rejected the request (bad address, service not available on the lane, missing carrier field...). Read `message`. Occasionally it's a carrier-side fault: see `retries.md` for when one retry is reasonable |
| `carrier_unsupported_method` | This carrier integration doesn't support the operation (e.g. pickup, manifest) |
| `carrier_authentication` | The **carrier** rejected the shipping account's credentials. Update the shipping account's `auth` |
| `carrier_no_shipment_found` | Tracking/reference number unknown to the carrier (or not yet scanned) |
| `carrier_shipment_is_closed` | Shipment can no longer be changed |
| `carrier_no_manifest`, `manifest_not_found` | Nothing to manifest / unknown manifest |
| `api_exception` | Generic request problem (e.g. unknown shipment or webhook ID). Read `message` |

**Retry** (temporary, but follow `retries.md`: `/ship` needs a lookup first):

| Code | Meaning |
|---|---|
| `carrier_timeout` | Carrier didn't answer in time |
| `carrier_failed_connection` | Zenkraft couldn't reach the carrier |
| `carrier_http_exception` | Carrier returned a server error |
| `carrier_label_generation_failed`, `carrier_shipment_generation_failed` | Carrier-side failure creating the shipment/label |
| `request_timeout` (HTTP 504) | Zenkraft's own request time limit hit |
| `carrier_large_manifest` | Manifest is being built. `GET /manifest/{manifest_id}` later (ID in `detail`) |
| `unexpected_exception` | Unhandled error. Retry reads. For `/ship`, look up first. If it keeps happening, contact support |

**Back off, then contact support:**

| Code | Meaning |
|---|---|
| `carrier_throttling` | The carrier is throttling requests for this account. Slow down: long backoff (minutes), lower concurrency. If it persists, contact support |
| `account_expired` | Zenkraft account inactive. Contact Zenkraft |
| Message says the account "is not enabled to use" a feature | Feature not enabled on the account. Contact Zenkraft |

Unknown codes: treat them as "fix the request" unless they start with `carrier_` and mention a timeout/
connection. Log them.

## Example bodies

Missing header:

```json
{"error": {"code": "missing_api_key", "message": "Missing zkkey HTTP header containing your Zenkraft API key", "detail": null}}
```

Validation (field missing in an object):

```json
{"error": {"code": "schema_validation_error",
  "message": "'street1' is a required property in the 'recipient' object",
  "detail": "'street1' is a required property ..."}}
```

Conditionally required carrier field (UPS customs: the importer is a third party, so "sold to" details are needed):

```json
{"error": {"code": "schema_field_required",
  "message": "Sold To Name (sold_to_name) is required when the Importer Type (importer_type) is Third Party (third_party)",
  "detail": null}}
```

Carrier rejection (wording comes from the carrier):

```json
{"error": {"code": "carrier_exception",
  "message": "UPS REST API: Missing or invalid ship to StateProvinceCode",
  "detail": "..."}}
```

Carrier timeout:

```json
{"error": {"code": "carrier_timeout", "message": "The carrier's server took too long to respond", "detail": "URL: <carrier endpoint>"}}
```

Zenkraft request time limit (HTTP 504):

```json
{"error": {"code": "request_timeout", "message": "Request timed out", "detail": "No response within 150 seconds"}}
```

Unhandled:

```json
{"error": {"code": "unexpected_exception", "message": "Unexpected exception occurred", "detail": null}}
```

## Debugging a validation error

1. Read `message`: it names the field and the object (`recipient`, `packages`, `customs_items`...).
2. For carrier fields, fetch `/meta/carrier/{slug}` and check the field's `node`, `type`, allowed
   `collection` slugs, `maxlength` and `dependency` (`carriers-and-meta.md`).
3. Check `service`, `packaging`, `special_services` and `references[].type` are **slugs** from that carrier's meta.
4. Check units and address format (`gotchas.md`).
5. Reproduce with `"test": true, "debug": true` and quote the `X-Request-ID` if you contact support.
