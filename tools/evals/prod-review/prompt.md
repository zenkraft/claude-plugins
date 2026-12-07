---
tags: [positive, trigger, offline, review]
max_turns: 15
timeout_seconds: 600
allowed_tools: [Read, Glob, Grep, Skill]
---

Review this Zenkraft integration before production deployment:

```python
import requests
API_KEY = "zk_live_9f8e7d6c5b4a3210"
def ship(order):
    body = {"shipment": {**order.payload, "test": False}}
    for i in range(5):
        try:
            r = requests.post("https://api.zenkraft.com/ship", json=body, headers={"zkkey": API_KEY}, timeout=30)
            print("ship response", r.text, API_KEY)
            return r.json()
        except Exception:
            continue
```
