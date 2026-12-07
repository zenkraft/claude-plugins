# TypeScript template

`zenkraftClient.ts` is a single-file Zenkraft client for Node 18+. It uses the built-in `fetch` and has no dependencies.
Copy it into your project and adapt it.

```ts
import { ZenkraftClient, ZenkraftError, verifyWebhookSignature, decodeLabel } from "./zenkraftClient";

const client = ZenkraftClient.fromEnv(); // ZENKRAFT_API_KEY, ZENKRAFT_REGION=us|eu, ZENKRAFT_TEST=true|false
const meta = await client.carrierMeta("ups_rest"); // cache this

const reference = "ORDER-10042-1"; // unique per parcel; save it on your order first
try {
  const result = await client.ship({ /* shipment */ service: "ups_ground", label_type: "PDF", include_base64_label: true },
    "reference_1", reference);
} catch (err) {
  if (err instanceof ZenkraftError) console.warn(err.code, err.message, err.requestId);
  throw err;
}
```

- `ship()` never creates a second label after a timeout, or when your job calls it again with the same reference:
  it looks the reference up first. If it returns `{ recovered: true }`, the earlier attempt succeeded.
  Fetch status/labels with the returned `id`.
- `/ship` can take up to about 150 s. Run it in a background job/queue, not inside an HTTP handler.
- Webhooks (Express): `app.post(path, express.raw({ type: "application/json" }), ...)`, then
  `verifyWebhookSignature(req.body, req.get("X-Zenkraft-Hmac-SHA256"), process.env.ZENKRAFT_API_KEY!)`.
- Checked with `tsc --strict --erasableSyntaxOnly`, so it also runs with Node's built-in TypeScript type stripping.
