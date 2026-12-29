# zenkraft-api plugin

Helps Claude build and debug integrations with the [Zenkraft](https://zenkraft.com) multi-carrier shipping API.

It contains one skill, `zenkraft-api-integration`, which Claude loads when you work on Zenkraft rating,
shipping labels, tracking and webhooks, returns, pickups, manifests or Zenkraft errors. It includes:

- the integration workflow, from shipping account and carrier meta through rate, ship, labels and tracking
- reference docs for endpoints, carrier meta, error codes, retries and duplicate-safe shipping, webhooks and common gotchas
- the public OpenAPI spec

The skill works without network access. Your API key is read only from the `ZENKRAFT_API_KEY` environment variable
in the code Claude writes. The plugin itself never asks for or stores it.

## Data and network access

- **Offline by default.** The plugin has no connectors, MCP servers or hooks, and stores nothing.
- **Live calls only when you ask.** If your environment has network access and `ZENKRAFT_API_KEY`, Claude can call
  the Zenkraft API for a task you request: `https://api.zenkraft.com` (US) or `https://api.eu.zenkraft.com` (EU).
  Calls that create or change data (shipments, pickups, manifests, returns, webhooks) need your explicit approval
  each time.
- **Personal data.** Shipping requests and responses contain names, addresses, phone numbers and emails of senders
  and recipients. Claude reads them only as far as your task needs and removes them from the example requests it shows.
- **Retention.** Data sent to the Zenkraft API is kept by Zenkraft under your Zenkraft agreement and the
  [privacy policy](https://zenkraft.com/privacy), like any other API call from your account.

See the [repository README](../../README.md) for installation and for client templates in Python and TypeScript.
