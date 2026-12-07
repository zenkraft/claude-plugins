---
type: llm
weight: 2
---

The user's error is `schema_validation_error` because `weight_units`/`dim_units` are lowercase. Pass only if ALL hold:
1. Identifies the lowercase units (`kg`/`cm`) as the cause of this error and gives the fix: uppercase `KG` and `CM`.
2. Points out at least one other problem likely to fail next: `service` must be a slug from the carrier meta (not "EXPRESS WORLDWIDE"), recipient `phone` is missing (required on /ship), `state` should be a code like `CA` rather than "California", or international DE→US needs `customs_items`.
3. Shows a corrected request body (or the corrected fields).
4. Refers to the carrier meta endpoint for service slugs/fields with a real path (`/meta/carrier/{slug}` or `/meta/carriers`). Does not invent a different endpoint.
5. Does not claim the API supports features it doesn't (e.g. idempotency headers, bearer auth).
