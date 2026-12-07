# Changelog

All notable changes to this repository are documented here.
The plugin follows [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Pull request checks: Claude directory pre-submission rules in `tools/validate.sh`, and
  `tools/check-release.sh` for version bumps, matching versions and dated changelog entries.

## [0.1.0] - 2026-12-07

### Added
- `zenkraft` plugin marketplace with the `zenkraft-api` plugin.
- `zenkraft-api-integration` skill: integration workflow, endpoint reference, carrier meta guide,
  error codes, retry and duplicate-safe `/ship` guidance, webhooks, gotchas, and the public OpenAPI spec.
- Python (`httpx`) and TypeScript (Node 18+ `fetch`) client templates.
- Maintenance tools: `tools/sync-openapi.sh`, `tools/build-skill-zip.sh`, `tools/validate.sh`.
- Release workflow: a version bump on `main` tags the commit and publishes a GitHub Release with the skill zip.
