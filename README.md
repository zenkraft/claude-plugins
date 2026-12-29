# Zenkraft plugins for Claude

Claude plugins for developers who integrate with the [Zenkraft](https://zenkraft.com) multi-carrier shipping API.

## What it does

The **`zenkraft-api`** plugin adds a skill that Claude loads automatically when you work with the Zenkraft API.
With it, Claude can:

- write client code for rating, shipping labels, tracking, returns, pickups and manifests
- build carrier-specific requests (services, packaging, special services, customs, references) from
  Zenkraft's live carrier metadata, instead of guessing carrier codes
- explain Zenkraft error codes and fix failing requests
- handle timeouts and retries safely, including **duplicate-safe** label creation
- set up and verify tracking webhooks
- write API clients in any language, following the same safety rules

It works in Claude Code, in claude.ai chat and in Cowork. It doesn't need network access or code execution:
its value is the knowledge it gives Claude and the code Claude writes for you.

## Install

### Claude Code

```
/plugin marketplace add zenkraft/claude-plugins
/plugin install zenkraft-api@zenkraft
```

### claude.ai and Cowork

- Install **Zenkraft API** from the Claude directory, **or**
- go to **Customize > Plugins > Add from a repository** and enter `zenkraft/claude-plugins`.

### Organizations (Team and Enterprise)

Admins can roll the plugin out to everyone: add this repository (or the directory listing) as an organization
plugin in the admin settings, or upload the skill zip (below) as an organization skill. Members then get the
skill without installing anything.

### Skill only (zip upload)

Download `zenkraft-api-integration.zip` from the [releases](https://github.com/zenkraft/claude-plugins/releases)
(or build it with `tools/build-skill-zip.sh`) and upload it in **Customize > Skills**.

## Using it

You need a Zenkraft account and API key. Keep the key in the environment variable `ZENKRAFT_API_KEY`, never
in code. Sandbox testing uses `"test": true` on requests, which sends them to the carriers' test systems.

Example prompts:

- "Add UPS shipping labels to my Django app via Zenkraft."
- "Compare UPS and FedEx rates for this parcel through Zenkraft and pick the cheapest 2-day option."
- "Why does my Zenkraft /ship return a validation error for DHL?" (paste the request and the error)
- "Handle Zenkraft tracking webhooks in Express, with signature verification."
- "My /ship request timed out. Is it safe to retry?"
- "What do I need to send for an international FedEx shipment with customs through Zenkraft?"

## Client templates

Tested single-file clients are in [`template-src/python`](template-src/python) and
[`template-src/typescript`](template-src/typescript). They aren't part of the plugin, to keep it small. Copy the files
into your project, or give them to Claude to adapt.

## Support

- Zenkraft API questions: support@zenkraft.com
- API reference: https://zenkraft.com/docs/api
- Problems with the plugin itself: open an issue in this repository.

## Repository layout

```
.claude-plugin/marketplace.json     marketplace "zenkraft"
plugins/zenkraft-api/               the plugin (skills only)
  skills/zenkraft-api-integration/  SKILL.md and reference/
template-src/python, /typescript    client templates to copy into a project (not part of the plugin)
tests/python, tests/typescript      offline tests for the client templates (not part of the plugin)
tests/fixtures/meta                 dated carrier meta snapshots used by the tests
tools/                              maintenance scripts (not part of the plugin)
```

Maintainers:

```
tools/sync-openapi.sh      # refresh reference/openapi.yaml from the Zenkraft API spec, then summarise changes
tools/openapi-check.py     # structural check of the spec and a diff against the previous one
tools/compact-openapi.py   # shrink the spec for the directory's text limit (sync-openapi.sh runs it)
tools/validate.sh          # strict plugin validation, skill checks, directory rules, forbidden-string scan
tools/check-release.sh     # version bump, matching versions, dated CHANGELOG entry (vs origin/main)
tools/release-notes.sh     # print the CHANGELOG entry for a version (used as the GitHub release notes)
tools/build-skill-zip.sh   # build dist/zenkraft-api-integration.zip
tools/run-evals.sh         # trigger + answer-quality evals (tools/evals), no network/code tools; costs model usage
python -m pytest -q tests/python                       # Python template tests (pip install -r tests/python/requirements-dev.txt)
(cd tests/typescript && npm ci && npm run typecheck && npm test)   # TypeScript template tests (Node 22.18+)
```

Releases: bump the version in `plugin.json` and `marketplace.json` and update `CHANGELOG.md`. When that reaches
`main`, `.github/workflows/release.yml` tags `v<version>`, creates the GitHub Release and attaches the skill zip.

Pull requests run both checks (`.github/workflows/pr-checks.yml`). A PR that changes the plugin must bump the
version and add a `## [X.Y.Z] - YYYY-MM-DD` CHANGELOG entry, unless it has the `skip-release` label (its changes
then ship with the next release). Private forbidden terms for the string scan go in the `FORBIDDEN_PATTERNS`
repository secret, one regex per line.

## License

[MIT](LICENSE)
