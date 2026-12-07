# Changelog

All notable changes to this repository are documented here.
The plugin follows [Semantic Versioning](https://semver.org/).

## [0.1.0] - Unreleased

### Added
- `zenkraft` plugin marketplace with the `zenkraft-api` plugin.
- `zenkraft-api-integration` skill: integration workflow, endpoint reference, carrier meta guide,
  error codes, retry and duplicate-safe `/ship` guidance, webhooks, gotchas, and the public OpenAPI spec.
- Python (`httpx`) and TypeScript (Node 18+ `fetch`) client templates.
- Maintenance tools: `tools/sync-openapi.sh`, `tools/build-skill-zip.sh`, `tools/validate.sh`.
- Release workflow: a version bump on `main` tags the commit and publishes a GitHub Release with the skill zip.
