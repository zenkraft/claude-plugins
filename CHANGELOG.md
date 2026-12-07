# Changelog

All notable changes to this repository are documented here.
The plugin follows [Semantic Versioning](https://semver.org/).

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
