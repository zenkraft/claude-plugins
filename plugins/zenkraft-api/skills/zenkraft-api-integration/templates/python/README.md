# Python template

`zenkraft_client.py` is a single-file Zenkraft client for Python 3.10+ that depends only on `httpx`.
Save the code block from `zenkraft_client.md` as `zenkraft_client.py` in your project and adapt it. Each `.md` file in this folder holds one source file, named in its heading. `webhook_fastapi.py` is an optional FastAPI example for receiving webhooks.

> The client was tested **offline only**, against mocked HTTP responses. It has never been run against the
> live API. Before you use it in production, run your own test-mode checks (see "Smoke test" below).

## Install and configure

```bash
pip install httpx
export ZENKRAFT_API_KEY=YOUR_API_KEY   # required. Never hardcode it
export ZENKRAFT_REGION=us       # us (default) or eu
export ZENKRAFT_TEST=true       # default. Accepts true/1 or false/0; anything else is an error
```

Test mode is on unless you set `ZENKRAFT_TEST=false` (or pass `test=False`). The client adds `test` to every
request body that supports it (rate, ship, track, cancel, pickup, manifest, returns). If your payload already
has a different `test` value, it raises `TestModeMismatchError` and sends nothing.

```python
from zenkraft_client import ZenkraftClient, ApiError, ZenkraftError

with ZenkraftClient.from_env() as client:          # or ZenkraftClient(key, region="eu", test=True)
    meta = client.carrier_meta("ups_rest")         # cached in memory for 1 h
    rates = client.rate({...shipment...})          # list of rates
    status = client.track(account_id, "1Z...")     # webhooks: false unless subscribe=True
```

## Errors

Each error is a subclass of `ZenkraftError`. Its `str()` never includes the API key, the request body, or `detail`.

| Class | Meaning |
|---|---|
| `ConfigurationError` (`TestModeMismatchError`) | Bad configuration or arguments. Nothing was sent |
| `ApiError` | Zenkraft returned an error envelope. Fields: `.code`, `.category` (from `classify()`), `.status`, `.request_id`, `.detail` (for logs only) |
| `TransportError` | No complete response (timeout, connection reset, deadline exceeded). The outcome is unknown |
| `InvalidResponseError` | A redirect, an HTML 404/405, an empty or non-JSON body, or an unexpected structure |

Retries depend on the operation kind. Reads, queries (rate, track, address validation) and repeatable writes
(webhook registration, manifest creation) are retried after transport errors, 5xx responses and temporary
carrier codes, with full-jitter exponential backoff, a bounded number of attempts and an overall deadline.
`carrier_throttling` uses a longer backoff (30 s base, at most 2 retries). `ship`, `cancel` and other
non-idempotent calls are never retried automatically. Use `request(method, path, kind=...)` for endpoints that
don't have a wrapper. By default GET is retried as a read and every other method is sent once.

Timeouts: each request has an overall deadline (30 s for reads, 90 s for carrier queries, 170 s for writes;
Zenkraft stops processing at 150 s). It covers sending the request and reading the whole body. The deadline is
checked between body chunks, so a server that trickles bytes can overrun it by up to one read wait.

## Shipping without duplicates

```python
result = client.ship(shipment, reference="ORDER-10042-1", reference_type="reference_1")
```

Use a unique `reference` for each parcel, and store it before you call `ship`. Take `reference_type` from the
carrier's `references` meta. For a return label, set `"type": "return"`. Run `ship` in a background job: it can
take about 150 s, plus time to reconcile.

| `result.status` | What happened | What to do |
|---|---|---|
| `created` | `POST /ship` succeeded | Store `result.response["shipment"]` and the labels now |
| `recovered` | A shipment with this reference already existed, or appeared during reconciliation | `result.shipment` is a list item. `labels_available` is False: there is no general way to re-fetch a label |
| `unknown_outcome` | The POST outcome is unknown and the lookup didn't find the shipment (`lookup_status`: not_found, incomplete or failed) | Don't ship again blindly. Retry `ship()` later with the same reference (it looks the reference up first), or check by hand |
| `requires_reconciliation` | More than one shipment has this reference (`result.matches`) | Check them and cancel the extras |

`ship()` raises `ApiError` when the request was definitely rejected (validation, authentication, account,
carrier rejection, unsupported or unclassified errors). It never raises for an unknown outcome.

What it guarantees: it looks the reference up before posting. It posts once. After an unknown outcome it looks
the reference up again, at 2, 5, 15 and 30 s within 120 s. By default it never posts a second time.

What it can't guarantee: the lookup (`GET /shipments`) is a substring search, and the reference it lists can
differ from the one you sent. So "not found" doesn't prove that the shipment doesn't exist.
`ShipPolicy(resubmit_if_not_found=True)` posts again, but only after a complete "not found" result, and it can
still create a duplicate. Reconcile your orders against `GET /shipments` regularly, and cancel any duplicates.

`ship_batch([(shipment, reference, reference_type), ...])` returns one result per item, in order. Unlike `ship()`,
it doesn't look the references up first, and the references must be unique. If the whole request is rejected, it
raises `ApiError`. Rejected items get the status `failed`, with `.error`. Items with an unknown outcome are
reconciled one at a time. The batch is never sent again.

## Labels

```python
from zenkraft_client import save_label
path = save_label(package, "/var/labels", "ORDER-10042-1", "PDF")   # base64 (include_base64_label: true)
data = client.download_label(package["label"])                       # URL label: returns bytes
```

`save_label` accepts only these label types: PDF, PNG, GIF, JPG, ZPL and EPL. It decodes base64 strictly
(missing or invalid data raises `InvalidResponseError`), accepts only safe file names that stay inside the
directory (otherwise `ConfigurationError`), and never overwrites a file. `download_label`
accepts only https URLs on the API host. It never follows redirects, caps the size, and never sends your API key.
Label URLs need no authentication, so treat them as secrets, and store the label bytes when you get them.

## Webhooks

`handle_webhook(raw_body, headers, store, api_keys)` returns `(status, body)` and works with any framework:

- 413: the body is too large (default limit 1 MiB).
- 401: the signature is missing or wrong.
- 400: the body isn't a JSON object.
- 500: `store.save()` raised. Zenkraft retries the delivery later.
- 200: the event was stored.

`store.save(event)` must store the event durably, and treat a duplicate `delivery_key` as success. The event's
`kind` is `tracking` or `return`. Use `checkpoint_keys(payload)` to upsert tracking history idempotently.
Pass `[current_key, previous_key]` while you rotate the API key. See `webhook_fastapi.py`
(`pip install fastapi uvicorn`). It passes the raw body, which is needed because the signature covers the exact bytes.

Logging: `on_request` / `on_response` hooks receive the method, path, status, request_id and duration, never
bodies or headers. Pass anything else you log through `redact()`.

## Illustrative vs production

The module docstring lists the parts that are production-ready and the parts that are illustrative. The
operation wrappers, meta cache, logging hooks, smoke test and the FastAPI store (in memory, not durable) are
examples to adapt. For asyncio, port the transport to `httpx.AsyncClient`.

## Smoke test

`python zenkraft_client.py` runs a single read-only `/track` of the test number `TEST100000005`, with
`webhooks: false`. It needs `ZENKRAFT_SHIPPING_ACCOUNT` and refuses to run unless test mode is on.

## Tests

The tests live in the repository, not in this skill. Run them from the repository root:

```bash
pip install -r tests/python/requirements-dev.txt
pytest -q tests/python
```
