# Timeouts, retries and reliable shipment creation

- **No idempotency.** There is no idempotency header and `/ship` doesn't dedupe. Each successful call creates a new,
  possibly billed shipment, **even if you never get the response**.
- Zenkraft stops at **150 seconds** (HTTP 504 `request_timeout`). It has no rate limit and sends no `Retry-After`;
  carriers can throttle an account (`carrier_throttling`).
- Nothing below is exactly-once. It reduces duplicates and makes the remaining risk visible.

## Timeouts

| Operation | Client deadline per request |
|---|---|
| Meta, lookups, other GETs | 30 s |
| `/rate`, `/track`, `/validate_address`, `/dopu`, `/pickup/availability` | 60 to 90 s |
| `/ship`, `/cancel`, `/pickup`, `/manifest`, batches | **160 to 180 s** |

Per-phase timeouts don't bound the total time: add an overall deadline per request, and one per operation including
reconciliation (about 5 minutes for a shipment). Run `/ship` in a background job.

## Retry policy

| Kind | Operations | Automatic retry |
|---|---|---|
| Read or quote | GETs, `/rate`, `/track`, `/validate_address`, `/dopu`, `/pickup/availability` | Yes |
| Repeatable write | `POST /webhook`, `POST /manifest` and `PUT /track` with the same data | Yes |
| Non-idempotent | `/ship`, `/cancel`, `/pickup`, `/returns`, `/returns/confirm`, `POST /shippingaccount`, `PATCH /ship` | **No.** Check state first |

- Retry only on no response, 5xx, an invalid response to a read, and the temporary codes in `errors.md`.
- Backoff: exponential with full jitter, base 1 s, cap 30 s, 3 to 4 attempts, inside the deadline.
- `carrier_throttling`: base 30 to 60 s, at most 2 retries, and lower concurrency for that shipping account.

## Creating shipments

**1. Unique reference.** `shipment.references[0].value` is the only handle for finding a lost shipment. Use one per `/ship`
call, unique across tenants, accounts, outbound/return and **test/live** (e.g. a `T` prefix in test). Take `type` from the
carrier's `references` meta and fit its `maxlength`. If a carrier has no usable reference, send every unknown outcome to a
person.

**2. Record before the call.** Store your logical id, the reference, shipping account, region, test/live, a hash of the
request, state, attempts, and later the shipment id, tracking numbers, request ID and error code.

| State | Meaning | Next |
|---|---|---|
| `PENDING` | Recorded | `IN_PROGRESS` |
| `IN_PROGRESS` | One worker holds the lease | any below |
| `SUCCEEDED` | Shipment returned, or exactly one found | final |
| `FAILED` | Definite rejection, nothing created | `PENDING` after the request is changed |
| `UNKNOWN_OUTCOME` | Can't tell yet | reconcile again later |
| `REQUIRES_RECONCILIATION` | Several matches, or gave up | a person decides |

**3. One writer.** Use a unique database constraint on the logical id and an atomic claim: a conditional update to
`IN_PROGRESS` with a lease, continuing only if one row changed. The lease outlasts the deadline. A worker taking over an
`IN_PROGRESS` record **looks up first**. In-process locks don't protect across processes.

**4. Call once, then classify.**
- Valid success: store ids, tracking numbers, labels and documents immediately.
- Validation, authentication, account, carrier rejection, unsupported: `FAILED`.
- Anything else (no response, timeout, 5xx, temporary codes, throttling, malformed 200): **unknown outcome**.

## Reconciling an unknown outcome

1. Search `GET /shipments` with the reference as `tracking_number`, `page_size=100`, through the last page. It matches
   substrings, so keep only an exact `reference_number` with the right `is_return` and `carrier`. Compare
   `shipping_account_id` through `GET /shipments/{id}`.
2. Repeat after about 2, 5, 15 and 30 s, within 2 minutes.
3. One match: recovered. Several: `REQUIRES_RECONCILIATION`; don't silently pick one.
4. None, or the search was incomplete or failed: stay `UNKNOWN_OUTCOME`. **By default don't resubmit.** Check again in
   minutes and alert a person. Not found isn't proof: records can lag, and tracking data can replace the listed reference.
5. Automatic resubmission is an explicit opt-in: only after a *complete* not-found, once, with the same reference,
   accepting the risk of a duplicate.

A recovered shipment has **no labels** (`labels.md`). Don't cancel and ship again automatically. Voiding a duplicate is a
deliberate decision. Compare your records with `GET /shipments` regularly.

## Batches and other calls

- **Batch `/ship`:** match results by position and reference. If the response is lost or has another length, every item is
  unknown. A `carrier_timeout` item is unknown: reconcile only that one. Never resend the whole batch.
- **Cancel:** after an unknown outcome, check the tracking stage first. Treat "already cancelled" as success.
- **Pickup:** a repeat may double-book. Check with the carrier or the user.
