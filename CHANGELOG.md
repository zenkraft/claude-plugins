# Changelog

All notable changes to this repository are documented here.
The plugin follows [Semantic Versioning](https://semver.org/).

## [0.2.3] - 2026-12-29

The plugin is much smaller, because the Claude plugin directory refused 0.2.2 for "Too much text to check".

### Changed
- `SKILL.md` and the reference guides are condensed to the essential rules, tables and one request example per topic.
- `openapi.yaml` is compacted: every operation, field and enum stays; examples, error responses, links and the long
  country, currency and locale lists are removed. `tools/sync-openapi.sh` now runs `tools/compact-openapi.py`.
- `webhooks.md` describes signature verification instead of including code snippets.

### Removed
- The Python and TypeScript client templates are no longer in the plugin. They stay in `template-src/`, with their
  READMEs. `tools/build-templates.py` is gone with the generated Markdown copies.

## [0.2.2] - 2026-12-29

### Changed
- `openapi.yaml`: the `carrier_logo` example no longer names an image file; `tools/sync-openapi.sh` strips image file
  extensions, and `tools/validate.sh` fails if text in the plugin names an image or font file.

### Removed
- Plugin icon, for now: the Claude plugin directory's automated review can't check images in a new plugin.

## [0.2.1] - 2026-12-10

Claude plugin directory compliance: the plugin now holds only Markdown, JSON, YAML and its PNG icon, under 500 KiB.

### Changed
- Client templates ship as Markdown, one file per source file with the code in a fenced block
  (`templates/python/zenkraft_client.md` -> `zenkraft_client.py`, and so on). The code is unchanged.
  The sources live in `template-src/` (outside the plugin); `tools/build-templates.py` generates the Markdown.
- Meta snapshots moved from the skill's `fixtures/meta/` to `tests/fixtures/meta/` (tests only).
- Plugin icon (`.claude-plugin/icon.png`, the Zenkraft mark, 1024 px).
- `displayName` "Zenkraft API" in `plugin.json` (the directory showed "Zenkraft Api").
- Directory listing links in `plugin.json`: documentation, support, privacy policy and terms of service; homepage is now zenkraft.com.
- Plugin README: data and network access (offline by default, Zenkraft API hosts for live calls, personal data, retention).
- `webhooks.md` verification snippets take the API key as a parameter instead of reading the environment.
- Documentation uses `YOUR_API_KEY` as the placeholder in `export ZENKRAFT_API_KEY=...` examples, and the reserved `example.com` as the example webhook host (was `your-domain.com`; `tools/sync-openapi.sh` now rewrites it too).
- `tools/validate.sh` checks the directory's allowed file types, the 500 KiB total and that the templates are
  in sync with `template-src/`.

## [0.2.0] - 2026-12-07

Reviewed against the API implementation, the public docs and the published OpenAPI spec. Several earlier
statements were wrong and are corrected below.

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
