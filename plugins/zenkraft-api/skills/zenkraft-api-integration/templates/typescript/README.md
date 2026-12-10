# TypeScript template

`zenkraftClient.ts` is a single-file Zenkraft client: Node 20+, built-in `fetch` and `node:crypto`, no runtime
dependencies. `webhookExpress.ts` is an optional Express adapter for webhooks. Save the code block from each `.md` file in this folder (`zenkraftClient.md`, `webhookExpress.md`) as the `.ts` file named in its heading, then adapt.

They are **illustrative templates**, tested offline against mocked responses. Before production, review them against
`reference/production-checklist.md`, wire in your own logging, storage and job queue, and run your own tests.

## Install and configure

Save the files. Nothing to install (Express only if you use `webhookExpress.ts`).

| Variable           | Values                                                                                                      |
| ------------------ | ----------------------------------------------------------------------------------------------------------- |
| `ZENKRAFT_API_KEY` | Required. Never hardcode, log or commit it.                                                                 |
| `ZENKRAFT_REGION`  | `us` (default) or `eu`. Anything else is a `ConfigurationError`.                                            |
| `ZENKRAFT_TEST`    | Unset, `true` or `1` = carrier test mode (default). `false` or `0` = production. Anything else is an error. |

```ts
import { ZenkraftClient } from "./zenkraftClient.ts";

const client = ZenkraftClient.fromEnv(); // or new ZenkraftClient({ apiKey, region: "eu", test: false })
const meta = await client.carrierMeta("ups_rest"); // cached in memory for 1 h
```

The client sets `test` on every body that supports it. A payload whose `test` differs from the client setting throws
`TestModeMismatchError` and nothing is sent.

## Shipping

```ts
const result = await client.ship(shipment, { reference: "ORDER-10042-1", referenceType: "reference_1" });
```

Persist the reference with your order **before** calling. Run `ship()` in a background job: `/ship` can take up to
~150 s, plus reconciliation (default up to 120 s). `ship()` never throws for an unknown outcome. It throws `ApiError`
for a definite request error (fix the request) and `ConfigurationError` for bad input.

| `result.status`           | Meaning and what to do                                                                                                                                                      |
| ------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `created`                 | Created now. `result.response` has the labels (`labelsAvailable: true`). Store them right away.                                                                             |
| `recovered`               | An existing shipment with this reference was found (`result.shipment`). `labelsAvailable: false`: list items carry no labels and labels generally can't be re-fetched.      |
| `unknown_outcome`         | The outcome could not be confirmed (lookup `not_found`, `incomplete` or `failed`). Don't call `/ship` blindly: reconcile later or ask a human. `result.lastError` says why. |
| `requires_reconciliation` | More than one shipment has this reference (`result.matches`). Pick one, cancel the others.                                                                                  |
| `failed`                  | `shipBatch()` only: a definite error for that item (`result.error`).                                                                                                        |

`shipBatch(items)` (2+ items) posts one array, returns results in input order, reconciles unknown items one by one by
reference and never resubmits the batch. It does not look references up first: use `ship()` to re-run a reference.

Lookup on its own: `findShipmentsByReference(reference, { shipmentType, carrier, shippingAccountId })` returns
`found`, `not_found`, `multiple`, `incomplete` or `failed`.

### Guarantees and non-guarantees

- Repeatable operations (reads, rate, track, address validation, webhook register, manifest create) retry on transport
  errors, 5xx, `request_timeout`, `unexpected_exception` and temporary carrier codes, with full-jitter backoff and an
  overall deadline. `carrier_throttling` backs off longer (30 s base, 2 retries, honours `Retry-After`).
- `ship`, `cancel` and other non-idempotent calls are never retried by the generic caller. `request(method, path, ...)`
  defaults to no retries for non-GET calls; pass `kind` only if the operation is safe to repeat.
- `ship()` looks the reference up before posting and after any unknown outcome, and does not resubmit by default.
  `policy.resubmitIfNotFound: true` (opt-in) resubmits only after a complete `not_found`.
- **Not guaranteed:** `not_found` is not proof that no shipment exists. The list can show a tracking-cache reference
  instead of the one you sent, and new shipments can appear late. Opting into resubmission accepts a small risk of a
  duplicate label: reconcile periodically and cancel duplicates.
- Every request has a timeout (fast 30 s, carrier 90 s, slow 170 s) covering the response body too. Pass
  `{ signal }` to cancel a call, including backoff and reconciliation sleeps.
- Redirects are refused (`InvalidResponseError`). Responses are validated before use.
- The API key lives in a private field. `JSON.stringify`, `util.inspect` and error messages never contain it, nor
  request bodies or the API's `detail` (kept on `ApiError.detail` for logs). Use `redact()` before logging payloads.

Errors: `ConfigurationError` (and `TestModeMismatchError`), `ApiError` (`code`, `category`, `status`, `requestId`,
`detail`), `TransportError` (no response; outcome unknown), `InvalidResponseError` (non-JSON, empty, wrong shape, 3xx,
HTML 404/405). All extend `ZenkraftError`. `classify(code, status)` gives the category.

## Labels

```ts
const pkg = result.response!.shipment.packages[0] as Record<string, unknown>;
await saveLabel(pkg, "./labels", "ORDER-10042-1_1", "PDF"); // base64 labels (include_base64_label: true)
const bytes = await client.downloadLabel(url); // label URLs
```

`saveLabel` accepts PDF, PNG, GIF, JPG, ZPL and EPL, decodes strict base64, refuses unsafe names and never overwrites.
`downloadLabel` accepts only https URLs on the API host, refuses redirects, stops at 10 MiB and never sends `zkkey`.
Label URLs need no auth: treat them as secrets and download promptly, they expire.

## Webhooks

```ts
import express from "express";
import { registerZenkraftWebhook } from "./webhookExpress.ts";

const app = express();
registerZenkraftWebhook(app, "/zenkraft/webhooks", { store, apiKeys: [process.env.ZENKRAFT_API_KEY!] });
app.use(express.json()); // after the webhook route: the signature needs the raw bytes
```

`handleWebhook(rawBody, headers, store, apiKeys)` is the framework-agnostic core: 413 over 1 MiB, 401 bad signature,
400 invalid JSON, 500 if `store.save` throws (Zenkraft retries), 200 once stored. `store.save(event)` must persist
durably before returning; put a unique constraint on `event.deliveryKey` and treat duplicates as success. Use
`checkpointKeys(payload)` for idempotent upserts of tracking history. Pass the old and new key during key rotation.

## Versions and tests

- Node 20.3+ (uses `AbortSignal.any`). TypeScript 5.x, checked with `strict`, `noUncheckedIndexedAccess`,
  `exactOptionalPropertyTypes` and `erasableSyntaxOnly`.
- Only erasable syntax, so it runs with Node's type stripping (Node 22.18+ / 23.6+) as well as with `tsc`. The adapter
  imports `./zenkraftClient.ts`; with `tsc` output, use `.js` or `rewriteRelativeImportExtensions`.
- Tests (offline, mocked `fetch`) are in the repository, not in the skill: `cd tests/typescript && npm ci && npm run
typecheck && npm test` (Node 22.18+).
