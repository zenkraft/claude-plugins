# Timeouts, retries and duplicate-safe shipping

What the API does (and doesn't do):

- **No idempotency keys.** Zenkraft doesn't accept an idempotency header, and `POST /ship` doesn't dedupe.
  Every successful `/ship` call creates a new carrier shipment and label, which may be billed.
- **No published request rate limit** on the shipping endpoints. Carriers can still throttle
  (`carrier_throttling`). Don't flood the API: keep concurrency modest and don't poll in tight loops.
- **Time limits.** Zenkraft gives a carrier call up to about 2 minutes and stops processing a request at
  150 seconds (HTTP 504 `request_timeout`). Most calls take a few seconds, but slow carriers exist.
- Errors are HTTP 400 with an `error.code`. Classify by code (`errors.md`), not by status.

## Client timeouts

| Operation | Suggested client timeout |
|---|---|
| `/meta`, `/shipments`, GETs | 30 s |
| `/rate`, `/track`, `/validate_address`, `/dopu` | 60–90 s |
| `/ship`, `/cancel`, `/pickup`, `/manifest`, batch requests | **160–180 s** (longer than Zenkraft's 150 s limit) |

A client timeout shorter than Zenkraft's limit causes avoidable "unknown outcome" cases on `/ship`.

## Which operations are safe to retry

| Safe to retry with backoff | Not safe to retry blindly |
|---|---|
| `GET` anything, `/meta/*`, `/rate`, `/track`, `/validate_address`, `/dopu`, `/pickup/availability` | `/ship` (use the lookup pattern below) |
| `POST /webhook` (deduped on callback URL + shipping account) | `/pickup` (may double-book). Check with the carrier/user first |
| `POST /manifest` with the same `tracking_numbers` (returns the existing manifest) | `/returns`, `/returns/confirm` |
| `PUT /track` with the same checkpoints | `/cancel`: a repeat usually fails with a carrier error once the first one succeeded. Treat "already cancelled" as success |
|  | `POST /shippingaccount`: list accounts first to avoid duplicates |

Retry only on a **retryable** outcome: a network error or timeout, HTTP 5xx/504, or error codes
`carrier_timeout`, `carrier_failed_connection`, `carrier_http_exception`, `carrier_label_generation_failed`,
`carrier_shipment_generation_failed`, `request_timeout`, `unexpected_exception`.
Never retry "fix the request" codes.

**Backoff:** exponential with full jitter, e.g. delay = random(0, min(cap, base × 2^attempt)),
base 1 s, cap 30 s, at most 3–4 attempts for interactive calls. For `carrier_throttling` use a much longer base
(e.g. 60 s), fewer attempts, and escalate to support if it continues.

## Duplicate-safe `/ship`

The risk: your client times out (or the connection drops) while the carrier has already created the label.
A naive retry creates a **second label**. Zenkraft stores `references[0].value` as the shipment's reference
number, so you can check for the shipment before retrying:

1. Before the first attempt, generate a **unique client reference** per shipment attempt group, e.g.
   `ORDER-10042-1` (order ID + parcel number). Put it in `shipment.references[0]`, with a `type` from the
   carrier's `references` meta, and respect its `maxlength`. Persist it with your order **before** calling `/ship`.
2. Call `POST /ship` with a client timeout above 150 s.
3. Success → store `shipment.id`, `tracking_number` and the labels. Done.
4. "Fix the request" error → don't retry. Surface the error.
5. **Unknown outcome** (network error, client timeout, HTTP 5xx/504, `request_timeout`, `unexpected_exception`)
   or a retryable carrier code → **look up before retrying**:
   - `GET /shipments?tracking_number=<client reference>&type=outbound&page_size=100` (`type=return` for a
     return label): a substring search over tracking and reference numbers, newest first. The response is
     `{"shipments": [...]}`. Read further pages (`page=2`, ...) until you find a match or get a page with fewer
     than 100 items.
   - Keep only items whose `reference_number` **equals** your reference (exact match), and
     `is_return` matches. Wait a few seconds and query again once, because the record can lag the carrier slightly.
   - Found → the shipment exists. Use its `id` / `tracking_number`, fetch status via `GET /ship/{id}` or
     `GET /shipments/{id}`, and get the label (see the caveat below). **Don't call `/ship` again.**
   - Not found → retry `/ship` with the **same** reference, with backoff, at most 2–3 times. After the last
     failed attempt, look up once more before reporting a failure.
   - Whenever you call `/ship` again for a reference you've used before (a job retry, a restart after a
     crash), run this lookup **first**. The templates' `ship()` always does.
6. If the label can't be recovered, `POST /cancel` the found shipment and create a new one, rather than
   leaving an orphan label that may be billed.

Caveats:
- In rare cases the lookup can miss a shipment that was created just before a timeout. Reconcile periodically:
  compare your orders with `GET /shipments` and void (`/cancel`) unexpected duplicates.
- Use a unique reference per parcel. The lookup is a substring match, so `ORDER-1` would also match
  `ORDER-10`. The exact-match filter on your side handles this.
- Label recovery after a lost response depends on the carrier. If `GET /ship/{id}` doesn't return the label
  you need, cancel and re-ship (step 6) or contact support.

### Batch `/ship`

Sending an array creates each shipment independently. Each array item in the response is a result or
an `{"error": ...}`. An item that ran out of time returns `unexpected_exception` with message
"Shipment creation is unknown." Run the lookup for that item only. Never re-send the whole batch.

## Other operations

- **Tracking:** prefer webhooks. If polling, use long intervals (hours) and `refresh: false` (default) so cached
  results are used, and stop at final stages.
- **Rate:** fine to retry, but rates are quotes. Don't cache them for long or across days.
- **Cancel:** on an unknown outcome, check status (`GET /ship/{id}` or `/track`) before repeating.
