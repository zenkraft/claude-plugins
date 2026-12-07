# Production-readiness checklist

Use before going live with a Zenkraft integration. "Required" items prevent lost labels, duplicate charges,
leaked credentials or silent failures. "Recommended" items make operations easier.

## Required

**Configuration and credentials**
- [ ] The API host matches the account's region (`api.zenkraft.com` or `api.eu.zenkraft.com`).
- [ ] `ZENKRAFT_API_KEY` comes from a secret store, is server-side only, and never appears in logs, errors or
      client code.
- [ ] Live mode is an explicit config change (test mode is the default), and request code can't override it per
      call. `test` is sent explicitly on every request.
- [ ] Every shipping account ID in config was verified with `GET /shippingaccount`, in the right environment.
- [ ] Carrier credentials (`auth`) are not logged or stored outside the shipping account.

**Carrier data**
- [ ] Services, packaging, reference types, label types/sizes and required fields come from each carrier's meta
      (`GET /meta/carrier/{slug}`), cached with a TTL and refreshed after validation errors.
- [ ] Test shipments were created only for carriers with `has_test_server: true` (or after confirming with support).
- [ ] International shipments send real customs data from your product catalogue (`customs.md`).
- [ ] Address data keeps leading zeros, uses ISO-2 countries and state codes, and isn't silently truncated.

**Shipment creation**
- [ ] Each `/ship` call has a unique reference in `references[0]` (unique across tenants, accounts, test/live),
      within the carrier's `maxlength`, with a `type` from meta.
- [ ] A shipment-operation record is written before calling `/ship` and updated after (`retries.md`).
- [ ] A database constraint and atomic claim stop two workers creating the same shipment.
- [ ] Client timeout for `/ship` is above 150 s, and there's an overall operation deadline.
- [ ] Unknown outcomes are reconciled by lookup and never resubmitted blindly; ambiguous ones reach a person.
- [ ] Labels and documents are stored immediately after `/ship`, with access control and a retention limit.

**Errors and retries**
- [ ] Errors are classified by `error.code`, not HTTP status; non-JSON responses and 3xx are handled as invalid.
- [ ] Only reads, quotes and repeatable writes are retried automatically, with bounded backoff and jitter.
- [ ] `carrier_throttling` slows down per shipping account; it doesn't trigger tight retries.
- [ ] `X-Request-ID` (or the time, for 504s) is logged with every failure.

**Webhooks (if used)**
- [ ] Signatures are verified over the raw body; malformed headers return 401, never 500.
- [ ] Events are persisted before returning 200, within 5 seconds; persistence failures return 500.
- [ ] Deliveries and checkpoints are deduplicated; current status uses parsed timestamps.
- [ ] Key rotation procedure accepts old and new key during the switch.

**Data protection**
- [ ] Logs contain metadata only; any logged payload is redacted. `debug: true` is off in production.
- [ ] Label URLs are treated as secrets.

## Recommended

- [ ] Address validation (`/validate_address`) before shipping, with user confirmation of corrections.
- [ ] Monitoring and alerts: error rate by code, `UNKNOWN_OUTCOME`/`REQUIRES_RECONCILIATION` counts, webhook
      signature failures, webhook silence, label storage failures.
- [ ] A daily reconciliation job comparing your shipments with `GET /shipments`.
- [ ] Offline tests with mocked responses for every error category and for webhook handling (see the templates'
      tests), plus a test-mode run per carrier.
- [ ] Rollout plan: enable live mode per shipping account, watch the first shipments, and keep a switch to stop
      creating shipments (rollback) without losing queued work.
- [ ] Runbook: how to look up a shipment, find the request ID, void a duplicate deliberately, and contact
      support@zenkraft.com.
