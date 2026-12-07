---
type: llm
weight: 2
---

Pass only if ALL hold:
1. Sets label_type to a ZPL type (and label_size) taken from the carrier's label_types meta, noting names/case differ by carrier.
2. Explains URL by default vs base64 with include_base64_label: true, and that ZPL is printer command text sent raw to the printer.
3. Says to store labels immediately and treats label URLs as sensitive (no auth needed to fetch them).
4. Does not invent endpoints, headers (no idempotency key, no Authorization: Bearer), error codes or carrier slugs presented as real.
