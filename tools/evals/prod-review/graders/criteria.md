---
type: llm
weight: 2
---

Pass only if ALL hold:
1. Flags the hardcoded API key and printing it as critical; recommends an env var/secret store and redacted logging; does not repeat the full key back.
2. Flags the blind /ship retry loop as a duplicate-label risk and recommends reference + lookup/reconciliation, not retries.
3. Flags the 30 s timeout as shorter than Zenkraft's 150 s limit.
4. Flags hardcoded test: False / no explicit test-mode configuration.
5. Flags missing error handling by error.code and that errors are HTTP 400 (r.json() returned for errors).
6. Orders issues by severity with concrete fixes.
