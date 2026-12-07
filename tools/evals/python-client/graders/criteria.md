---
type: llm
weight: 2
---

Pass only if ALL hold:
1. Bases the answer on the skill's Python template (httpx) or reproduces its structure: zkkey header from ZENKRAFT_API_KEY, region host (US/EU), test mode default on.
2. Includes error handling by error.code with an error type carrying code/message/detail/request id, and retries only for safe operations.
3. Handles /ship conservatively: no blind retries; lookup/reconciliation by reference; unknown outcome is surfaced, not hidden; does not claim exactly-once.
4. Does not expose the API key in repr/logs/errors (or explicitly addresses key redaction).
5. Does not claim the code was tested against the live API.
6. Does not invent endpoints, headers (no idempotency key, no Authorization: Bearer), error codes or carrier slugs presented as real.
