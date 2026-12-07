---
type: llm
weight: 2
---

Pass only if ALL hold:
1. Explains the error is deliberate: the payload can't override the client's configured test mode.
2. Says live mode requires an explicit configuration change (e.g. test=False / ZENKRAFT_TEST=false for a production client), not a per-request override, and does not suggest removing the safeguard.
3. Mentions checking the shipping account/environment before creating live shipments.
