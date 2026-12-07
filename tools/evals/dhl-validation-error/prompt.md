---
tags: [positive, trigger, offline]
max_turns: 15
timeout_seconds: 600
allowed_tools: [Read, Glob, Grep, Skill]
---

why does my Zenkraft /ship return a validation error for DHL? This is what I send and what I get back:

```json
{"shipment": {"shipping_account": "5190163571408896", "service": "EXPRESS WORLDWIDE", "packaging": "your_packaging",
  "dim_units": "cm", "weight_units": "kg",
  "sender": {"name": "Acme", "street1": "Hauptstr. 1", "city": "Berlin", "postal_code": "10115", "country": "DE", "phone": "+49301234567"},
  "recipient": {"name": "Jane Doe", "street1": "1 Market St", "city": "San Francisco", "state": "California", "postal_code": "94105", "country": "US"},
  "packages": [{"weight": 2, "length": 30, "width": 20, "height": 10}]}}
```

```json
{"error": {"code": "schema_validation_error", "message": "'kg' is not one of ['KG', 'LB']", "detail": "..."}}
```
