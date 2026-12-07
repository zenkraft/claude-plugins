# Timeouts, retries and reliable shipment creation

## Contents
- What the API guarantees (and doesn't)
- Timeouts
- Operation kinds and retry policy
- Backoff and throttling
- Creating shipments reliably: references, operation state, concurrency
- Looking up a shipment and its possible results
- Unknown outcomes: reconciliation
- Recovered shipments and labels
- Batch `/ship`
- Other operations

## What the API guarantees (and doesn't)

- **No idempotency.** There is no idempotency-key header, and `POST /ship` doesn't dedupe. Every successful
  `/ship` creates a new carrier shipment and label, which may be billed, **even if you never receive the
  response**.
- **No request rate limit** on the public endpoints and no `Retry-After` from Zenkraft. Carriers can still
  throttle a shipping account (`carrier_throttling`). Keep concurrency modest per shipping account.
- **Time limits.** Zenkraft gives a carrier call up to about 2 minutes and stops processing a request at
  150 seconds (HTTP 504 `request_timeout`). Most calls take a few seconds.
- Errors are HTTP 400 with an `error.code`. Classify by code (`errors.md`), not by status.

Nothing below makes shipment creation exactly-once. It reduces duplicates and makes the remaining risk
visible, so a person (or your reconciliation job) can decide.

## Timeouts

| Operation | Suggested overall client deadline per request |
|---|---|
| `/meta`, `/shipments`, other GETs | 30 s |
| `/rate`, `/track`, `/validate_address`, `/dopu`, `/pickup/availability` | 60–90 s |
| `/ship`, `/cancel`, `/pickup`, `/manifest`, batches | **160–180 s** (longer than Zenkraft's 150 s limit) |

- Set connect (≈10 s), read, write and pool timeouts, **and** an overall deadline per request: per-phase timeouts
  alone (e.g. Python `httpx.Timeout`) don't bound the total time. The templates enforce both.
- Also set an overall **operation** deadline that covers retries and reconciliation (e.g. 5 minutes for a
  shipment), so a worker can't hang.
- A client timeout shorter than Zenkraft's limit turns slow successes into avoidable unknown outcomes on `/ship`.
- Run `/ship` in a background job when a web request can't wait about 3 minutes.

## Operation kinds and retry policy

| Kind | Operations | Automatic retry |
|---|---|---|
| Read | `GET` anything, `/meta/*`, `/shipments`, `/webhook` GET | Yes, on temporary/infrastructure errors |
| Query with external calls | `/rate`, `/track` with `"webhooks": false`, `/validate_address`, `/dopu`, `/pickup/availability` | Yes, same rules (they call carriers or other services; repeating has no lasting effect) |
| Repeatable write | `POST /webhook` (deduped on callback + shipping account), `POST /manifest` with the same `tracking_numbers` (returns the existing manifest), `PUT /track` with the same checkpoints, `/track` with webhooks on | Yes |
| Non-idempotent | `/ship`, `/cancel`, `POST /pickup`, `POST /returns`, `POST /returns/confirm`, `POST /shippingaccount`, `PATCH /ship` (upload) | **No.** After an unknown outcome, check state first (below) |
| Asynchronous | `GET /manifest/{id}` after `carrier_large_manifest` | Poll with growing delays (minutes) inside a deadline |

Retry only on: no response / transport error, HTTP 5xx and 504, an invalid response on a read, and the codes
`carrier_timeout`, `carrier_failed_connection`, `carrier_http_exception`, `carrier_label_generation_failed`,
`carrier_shipment_generation_failed`, `request_timeout`, `unexpected_exception`. Never retry "fix the request",
authentication, account, carrier rejection, unsupported or unclassified codes.

## Backoff and throttling

- Exponential backoff with full jitter: delay = random(0, min(cap, base × 2^attempt)); base 1 s, cap 30 s, at
  most 3–4 attempts for interactive calls, always inside the operation deadline.
- `carrier_throttling`: a separate, slower policy: base 30–60 s, at most 2 retries, and lower the concurrency
  for that shipping account (a per-account queue or semaphore). Honour a `Retry-After` header if a proxy in
  between sends one; Zenkraft doesn't. If throttling continues, contact support.
- Validate your own retry settings (attempts ≥ 1, delays > 0, cap ≥ base) so a config typo can't create a
  tight loop.

## Creating shipments reliably

### 1. The reference identifies one logical `/ship` call

Zenkraft stores `shipment.references[0].value` as the shipment's reference number (shipment level; package
references are not used for this). That's the only handle for finding a shipment whose response you lost.

- One reference per **logical `/ship` call**: a multi-package shipment created in one call has one reference.
  If you create parcels as separate `/ship` calls, each call needs its own reference (`ORDER-10042-P1`, `-P2`).
- Make it unique across everything that shares the Zenkraft account: tenants, shipping accounts, outbound vs
  return, **test vs live** (test shipments are listed alongside live ones with no flag), and regions if you
  reuse IDs. Example: `<tenant>-<order>-<seq>` plus an environment marker in test, such as a `T` prefix.
- Respect the carrier's `references` meta: pick a `type` slug from it (never assume `reference_1`), and keep the
  value within that type's `maxlength`. Zenkraft doesn't truncate, the carrier may reject or cut long values,
  and an unknown `type` is silently replaced by the carrier's first reference type. Don't truncate yourself in
  a way that makes two references equal: use a short ID (e.g. a base32 counter) if the limit is tight.
- If the customer already sends their own reference in `references[0]`, keep it only if it's unique per call;
  otherwise put your operation reference first and theirs after it.
- If a carrier has no usable reference type, or `maxlength` is too short for a unique value, you can't find
  lost shipments by reference. Treat every unknown outcome for that carrier as "requires reconciliation" (manual
  check or carrier tools) and never resubmit automatically.

### 2. Persist the operation before the first request

Keep a shipment-operation record in your database, written **before** calling `/ship`:

| Field | Notes |
|---|---|
| logical id | your idempotency key for the shipment (e.g. order id + parcel group) |
| reference | the value sent in `references[0]` |
| shipping account, region, environment (test/live), shipment type (outbound/return) | identity of where it was sent |
| request fingerprint | hash of the canonical request body, to detect a changed retry; don't store the full payload unless you must |
| state, attempt count, timestamps | see states below |
| Zenkraft shipment id, tracking numbers, last request id, last error code | outcome |

States and allowed transitions:

| State | Entered when | Next |
|---|---|---|
| `PENDING` | record created | `IN_PROGRESS` |
| `IN_PROGRESS` | a worker holds the lease and is calling `/ship` or reconciling | `SUCCEEDED`, `FAILED`, `UNKNOWN_OUTCOME`, `REQUIRES_RECONCILIATION` |
| `SUCCEEDED` | `/ship` returned a valid shipment, or exactly one existing shipment was found | final |
| `FAILED` | a definite "fix the request" or rejection error; nothing was created | `PENDING` only after the request is changed (new fingerprint) |
| `UNKNOWN_OUTCOME` | no valid response and the lookup couldn't settle it before the deadline | `IN_PROGRESS` (scheduled reconciliation), `REQUIRES_RECONCILIATION` |
| `REQUIRES_RECONCILIATION` | several matching shipments, or reconciliation gave up | resolved by a person or a reconciliation job → `SUCCEEDED` / `FAILED` |

### 3. One writer per logical shipment

Two workers that both look up, find nothing and call `/ship` create two labels. Prevent that in your database:

- a **unique constraint** on the logical id (and on reference + shipping account + environment + region);
- an **atomic claim**: `UPDATE ... SET state='IN_PROGRESS', lease_owner=?, lease_expires_at=? WHERE logical_id=?
  AND (state IN ('PENDING','UNKNOWN_OUTCOME') OR lease_expires_at < now)` and proceed only if one row changed;
- a lease longer than the operation deadline, so a crashed worker's claim expires and another worker can resume;
- a worker that takes over an `IN_PROGRESS` record with attempts > 0 must treat it as an unknown outcome and
  **look up first**, never POST blindly.

In-process locks (threading locks, a single Node event loop) don't protect you across processes or hosts. A
distributed lock (e.g. Redis) works too, but the database constraint is still needed as the final guard.
`templates/python/ship_operations.py` implements this pattern with SQLite as a reference; port the SQL to your
database.

### 4. Call `/ship`

Client timeout above 150 s. Then:

- Valid success → store `shipment.id`, `tracking_number`, labels and documents **immediately** → `SUCCEEDED`.
- "Fix the request", authentication, account, carrier rejection or unsupported → `FAILED`. Nothing was created.
- Anything else (no response, client timeout, 5xx/504, `request_timeout`, `unexpected_exception`, temporary
  carrier codes, `carrier_throttling`, a malformed or empty 200) → **unknown outcome** → reconcile.

## Looking up a shipment

`GET /shipments?tracking_number=<reference>&type=outbound|return&page_size=100&page=N` searches tracking and
reference numbers by **substring**, newest first, and returns `{"shipments": [...]}`. Read further pages until
you get a page with fewer than 100 items.

Keep only exact matches: `reference_number == reference`, `is_return` matching the shipment type, `carrier`
matching if you know it. The list has no shipping account and no test/live flag: for candidates, call
`GET /shipments/{id}` and compare `shipping_account_id`. Test vs live can only be told apart by your reference
scheme.

A lookup has one of these results, and only the first is conclusive:

| Result | Meaning | Action |
|---|---|---|
| found | exactly one exact match | Use it (recovered) |
| multiple | more than one exact match | Duplicates already exist → `REQUIRES_RECONCILIATION`; don't pick the newest silently |
| not_found | search complete, no exact match | **Not proof** it doesn't exist (see below) |
| incomplete | stopped before the last page (page cap or deadline) | Unknown |
| failed | the lookup request itself failed | Unknown |

Why `not_found` isn't proof: the record can appear a few seconds after the carrier responds, and once tracking
data exists the list can show the reference from the tracking result instead of the one you sent.

## Unknown outcomes: reconciliation

1. Look up with increasing delays (e.g. 2, 5, 15, 30 s) inside an overall reconciliation deadline (e.g. 2 min).
2. found → `SUCCEEDED` (recovered). multiple → `REQUIRES_RECONCILIATION`.
3. Still not found, incomplete or failed at the deadline → `UNKNOWN_OUTCOME`. **Default: don't resubmit.**
   Schedule another reconciliation later (minutes), and alert a person if it stays unknown.
4. Automatic resubmission is an **explicit opt-in** per integration: only after a *complete* `not_found`, with
   the **same** reference, at most once, and accept the residual duplicate risk. Never after `incomplete`,
   `failed` or `multiple`.
5. Periodically compare your `SUCCEEDED`/`UNKNOWN_OUTCOME` records with `GET /shipments` to catch
   duplicates; voiding one (`/cancel`) is a deliberate decision, because cancelling has its own effects.

The templates' `ship()` follows this flow and returns a result instead of raising for unknown outcomes:

| `status` | Meaning |
|---|---|
| `created` | New shipment; full `/ship` response with labels |
| `recovered` | An existing shipment with this reference was found; list data only, **no labels** (`labels_available: false`) |
| `unknown_outcome` | Couldn't establish whether it was created. Don't call `/ship` again without the steps above |
| `requires_reconciliation` | Several matching shipments |
| `failed` (batch items only) | Definite error for that item |

## Recovered shipments and labels

Labels and documents arrive only in the `/ship` response (URL or base64). After a lost response:

- Label URLs from the lost response are gone with it. `GET /shipments` doesn't return labels, and
  `GET /ship/{id}` doesn't return them in general (it works only for a few carrier integrations).
- Some carriers offer reprints in their own tools; ask Zenkraft support with the shipment id and request ID.
- Don't cancel and re-ship automatically just because the label is missing: cancellation can fail, have fees, or
  conflict with a pickup or manifest. Make it a deliberate decision by a person or an explicit business rule.

## Batch `/ship`

An array body creates each shipment independently and returns results **in input order**, each a result or an
`{"error": ...}`.

- Correlate items by position **and** by reference; if the response array has a different length, or the whole
  response is lost, treat every item as an unknown outcome.
- A timed-out item returns `carrier_timeout` ("The carrier did not respond in time for this shipment request."):
  its outcome is unknown. Reconcile that item only.
- Never re-send the whole batch. Re-send only items that ended `FAILED` (after fixing them) or that were
  reconciled as not created under your opt-in policy, each with its own reference.
- Multi-package shipments in a batch are one item each, with one reference.

## Other operations

- **Tracking:** prefer webhooks. If polling, use long intervals (hours), `refresh: false` (default) so cached
  results are used, `webhooks: false` for one-off checks, and stop at final stages.
- **Rate:** fine to retry, but rates are quotes. Don't cache them for long or across days.
- **Cancel:** on an unknown outcome, check status (`POST /track` with `"webhooks": false`, or the shipment's
  tracking stage in `GET /shipments/{id}`) before repeating. A repeat usually fails with a carrier error once the
  first one succeeded; treat "already cancelled" as success.
- **Pickup:** a repeat may double-book. Check with the carrier or the user first.
