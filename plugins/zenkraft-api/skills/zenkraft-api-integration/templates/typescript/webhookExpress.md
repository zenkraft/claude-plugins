# webhookExpress.ts

Save the code block below as `webhookExpress.ts` in your project, then adapt it.
Generated from `template-src/typescript/webhookExpress.ts` by `tools/build-templates.py`; do not edit by hand.

````typescript
/**
 * Express adapter for Zenkraft webhooks: a thin wrapper around handleWebhook() from zenkraftClient.ts.
 *
 *   import express from "express";
 *   import { registerZenkraftWebhook } from "./webhookExpress.ts";
 *
 *   const app = express();
 *   registerZenkraftWebhook(app, "/zenkraft/webhooks", { store, apiKeys: [process.env.ZENKRAFT_API_KEY!] });
 *   app.use(express.json()); // global JSON parsing AFTER the webhook route
 *
 * Why express.raw() on the route, registered before any global express.json():
 * the signature is an HMAC over the exact bytes Zenkraft sent. express.json() consumes the stream and replaces
 * req.body with a parsed object; re-serialising it changes the bytes (spacing, key order, unicode escapes) and
 * every signature check fails. A body parser only runs once per request, so a global express.json() registered
 * earlier would win. express.raw() keeps req.body as a Buffer and enforces the size limit.
 *
 * Requires express (4.17+ or 5) in your project. With tsc instead of Node type stripping, change the import
 * below to "./zenkraftClient.js" or enable rewriteRelativeImportExtensions.
 */
import express from "express";
import type { Express, Request, Response } from "express";
import { handleWebhook, type WebhookStore } from "./zenkraftClient.ts";

export interface ZenkraftWebhookOptions {
  /** Durable store (DB row or queue). save() must finish before the 200 is sent. */
  store: WebhookStore;
  /** Current API key, plus the previous one while rotating. */
  apiKeys: readonly string[];
  /** Default 1 MiB. */
  maxBodyBytes?: number;
}

export function registerZenkraftWebhook(app: Express, path: string, options: ZenkraftWebhookOptions): void {
  const maxBodyBytes = options.maxBodyBytes ?? 1024 * 1024;
  // Accept any content type so the raw bytes are always kept; handleWebhook validates the JSON itself.
  // express.raw rejects larger bodies with 413 before the handler runs.
  const rawBody = express.raw({ type: () => true, limit: maxBodyBytes });

  app.post(path, rawBody, (req: Request, res: Response): void => {
    const body: unknown = req.body;
    // Without a body (e.g. some clients send none) express.raw leaves {}: treat it as empty bytes.
    const bytes = Buffer.isBuffer(body) ? body : Buffer.alloc(0);
    handleWebhook(bytes, req.headers, options.store, options.apiKeys, { maxBodyBytes })
      .then((result) => {
        res.status(result.status).type("text/plain").send(result.body);
      })
      .catch(() => {
        // Configuration problem (e.g. no API key): answer 500 so Zenkraft retries once it is fixed.
        res.status(500).type("text/plain").send("webhook handler misconfigured");
      });
  });
}
````
