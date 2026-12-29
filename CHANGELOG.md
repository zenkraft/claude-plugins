# Changelog

All notable changes to this repository are documented here.
The plugin follows [Semantic Versioning](https://semver.org/).

## [0.2.3] - 2026-12-29

A smaller, more focused plugin: about 75% less text for Claude to work through.

### Changed
- The skill and reference guides are condensed to the essential rules, tables and request examples.
- `openapi.yaml` is more compact and still covers every operation and field. Error responses are described in
  `errors.md`; country, currency and locale values refer to their standards instead of listing every code.
- `webhooks.md` explains signature verification for any language instead of showing two code snippets.

### Moved
- The Python and TypeScript client templates are now in [`template-src/`](https://github.com/zenkraft/claude-plugins/tree/main/template-src)
  in this repository instead of inside the plugin. The code is unchanged.

## [0.2.2] - 2026-12-29

### Changed
- Simplified the `carrier_logo` example in `openapi.yaml`.

### Removed
- The bundled plugin icon.

## [0.2.1] - 2026-12-10

### Added
- Plugin README: what data the plugin uses and when it accesses the network.
- Links to documentation, support, privacy policy and terms of service on the plugin listing.
- Plugin icon and the display name "Zenkraft API".

### Changed
- Client templates ship as Markdown files with the code in a fenced block. The code is unchanged.
- Webhook verification snippets take the API key as a parameter instead of reading the environment.
- Examples use `YOUR_API_KEY` and `example.com` as placeholders.

## [0.2.0] - 2026-12-07

Every guide was checked against the API implementation, the public docs and the published OpenAPI spec. This
release corrects several statements from 0.1.x, listed below.

### Changed (breaking for code copied from the templates)
- Client templates rewritten (Python and TypeScript, same behaviour): `ship()` returns a result with status
  `created`, `recovered`, `unknown_outcome` or `requires_reconciliation` instead of raising or retrying, and never
  resubmits after an unknown outcome unless explicitly enabled. Distinct error types (`ApiError`,
  `TransportError`, `InvalidResponseError`, `ConfigurationError`) with an error category; operation-aware retry.
- The 0.1.1 wording that `ship()` "can't create a second label" was too strong: no client can guarantee that,
  because `/ship` has no idempotency and the shipment lookup can't prove absence. The docs now say so.

### Fixed (documentation)
- `GET /ship/{id}` works only for a few carrier integrations and doesn't return labels in general: no longer
  recommended for status or label recovery.
- Several conditions arrive as `api_exception` with a specific message (e.g. unknown shipping account, ship date in
  the past, unknown webhook), not as their own codes.
- Batch `/ship`: a timed-out item returns `carrier_timeout`. Batch `/track` leaves failed items out.
- Unknown `references[].type` values are silently replaced by the carrier's first reference type, not rejected.
- `shipping_documents` are URLs unless `include_base64_label` is set; label URLs need no auth and expire.
- Webhook `shipping_account_id` is an integer. `POST /track` subscribes to webhooks unless `"webhooks": false`.
- Test mode: carriers without a test server aren't blocked; test shipments are stored and listed without a flag.
- Carrier meta dependencies: exact evaluation rules (list = OR, related field must be present, exact match).
- `openapi.yaml`: added `PATCH /ship` and `PUT /track`; `POST /location` returns 201.

### Added
- Skill: narrower activation description; operating modes, source-of-truth order, task routing, live-call
  permissions, troubleshooting format, untrusted-content rule; `README.md` with version, sources and limitations.
- Reference: `customs.md`, `labels.md`, `security.md`, `production-checklist.md`; operation states, concurrency and
  reconciliation in `retries.md`; error categories in `errors.md`; webhook architecture, dedupe and key rotation.
- Templates: test-mode lock, key redaction, no redirects, overall request deadlines, safe label save/download,
  webhook handlers that persist before acknowledging (FastAPI, Express); Python `meta_check.py` and
  `ship_operations.py`; dated meta snapshots in `fixtures/meta/`.
- Offline test suites for both templates (`tests/`), run in CI; 23 new skill evaluation scenarios
  (positive, negative, adversarial) in `tools/evals`.
- `tools/openapi-check.py`: spec structure checks and change summary, run by `tools/sync-openapi.sh`.

## [0.1.1] - 2026-12-07

### Fixed
- Client templates: the duplicate-safe `ship()` now looks the reference up before the first `/ship` call and
  once more after the last failed attempt, so calling it again with the same reference can't create a second
  label. The lookup filters by shipment type (outbound/return) and reads every page of `GET /shipments`.
- TypeScript template: a timeout while reading the response body is now a retryable `ZenkraftError`, and an
  unknown `ZENKRAFT_REGION` fails at start-up. Python template: an unknown region raises a clear `ValueError`.
- Webhook signature checks (Python template and `webhooks.md`) return `False` instead of raising on a
  non-ASCII header.
- `openapi.yaml` and `endpoints.md`: `GET /shipments` returns `{"shipments": [...]}` and takes `page`/`page_size`.

### Added
- Pull request checks: Claude directory pre-submission rules in `tools/validate.sh`, and
  `tools/check-release.sh` for version bumps, matching versions and dated changelog entries.
- The release workflow only releases `main` and validates the plugin before publishing.

## [0.1.0] - 2026-12-07

### Added
- `zenkraft` plugin marketplace with the `zenkraft-api` plugin.
- `zenkraft-api-integration` skill: integration workflow, endpoint reference, carrier meta guide,
  error codes, retry and duplicate-safe `/ship` guidance, webhooks, gotchas, and the public OpenAPI spec.
- Python (`httpx`) and TypeScript (Node 18+ `fetch`) client templates.
- Maintenance tools: `tools/sync-openapi.sh`, `tools/build-skill-zip.sh`, `tools/validate.sh`.
- Release workflow: a version bump on `main` tags the commit and publishes a GitHub Release with the skill zip.
