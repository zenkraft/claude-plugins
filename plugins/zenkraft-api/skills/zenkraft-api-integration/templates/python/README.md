# Python template

`zenkraft_client.py` is a single-file Zenkraft client (Python 3.9+, `httpx`). Copy it into your project and adapt it.

```python
from zenkraft_client import ZenkraftClient, ZenkraftError, verify_webhook_signature

client = ZenkraftClient.from_env()          # ZENKRAFT_API_KEY, ZENKRAFT_REGION=us|eu, ZENKRAFT_TEST=true|false
meta = client.carrier_meta("ups_rest")      # cache this
rates = client.rate({"shipping_account": "...", "sender": {...}, "recipient": {...},
                     "packaging": "your_packaging", "dim_units": "IN", "weight_units": "LB",
                     "packages": [{"weight": 2}]})

reference = "ORDER-10042-1"                 # unique per parcel; save it on your order first
try:
    result = client.ship({...same shipment..., "service": rates[0]["service_type"], "label_type": "PDF",
                          "include_base64_label": True}, "reference_1", reference)
except ZenkraftError as err:
    log.warning("zenkraft %s %s request_id=%s detail=%s", err.code, err.message, err.request_id, err.detail)
    raise
```

- `ship()` never creates a second label after a timeout, or when your job calls it again with the same reference:
  it looks the reference up first. If it returns `{"recovered": True}`, the earlier attempt succeeded.
  Fetch status/labels with the returned `id`.
- `/ship` can take up to about 150 s. Call it from a background job, not inside a web request.
- Webhooks: pass the **raw** body bytes to `verify_webhook_signature(raw, request.headers["X-Zenkraft-Hmac-SHA256"], api_key)`.
- Run `python zenkraft_client.py` with `ZENKRAFT_SHIPPING_ACCOUNT` set for a test-mode smoke test.
