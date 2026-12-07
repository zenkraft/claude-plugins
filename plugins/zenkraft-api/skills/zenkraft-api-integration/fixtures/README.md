# Fixtures

`meta/*.json` are abridged snapshots of `GET /meta/carrier/{slug}` responses, for offline work and tests:

- `ups_rest.json`: current UPS integration (conditional billing/customs fields, `anyOf` and `is_international` dependencies, special services with nested fields).
- `dhl.json`: a legacy integration with `deprecated_by: "my_dhl_express"`, kept to show what an older carrier definition looks like.

Each file is `{"_snapshot": {...provenance, what was abridged...}, "meta": {...}}`. `meta_check.load_meta_snapshot()` unwraps it.
Lists were shortened, so a slug that is valid for the real carrier can be missing here. These are snapshots, not guaranteed current:
fetch live meta (`GET /meta/carrier/{slug}`) before building real requests.
