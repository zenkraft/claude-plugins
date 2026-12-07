# zenkraft-api plugin

Helps Claude build and debug integrations with the [Zenkraft](https://zenkraft.com) multi-carrier shipping API.

It contains one skill, `zenkraft-api-integration`, which Claude loads when you work on Zenkraft rating,
shipping labels, tracking and webhooks, returns, pickups, manifests or Zenkraft errors. It includes:

- the integration workflow, from shipping account and carrier meta through rate, ship, labels and tracking
- reference docs for endpoints, carrier meta, error codes, retries and duplicate-safe shipping, webhooks and common gotchas
- the public OpenAPI spec
- client templates in Python and TypeScript

The skill works without network access. Your API key is read only from the `ZENKRAFT_API_KEY` environment variable
in the code Claude writes. The plugin itself never asks for or stores it.

See the [repository README](../../README.md) for installation.
