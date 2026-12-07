/**
 * Minimal Zenkraft API client for Node 18+ (built-in fetch, no dependencies).
 *
 *   export ZENKRAFT_API_KEY=...     // never hardcode the key
 *   export ZENKRAFT_REGION=us       // or "eu"
 *   export ZENKRAFT_TEST=true       // carrier test mode; set "false" only in production
 *
 * Covers auth, region, test mode, timeouts, retries for safe operations only, typed errors,
 * rate, a duplicate-safe ship, track, cancel, carrier meta and webhook signature verification.
 */
import { createHmac, timingSafeEqual } from "node:crypto";

const BASE_URLS = { us: "https://api.zenkraft.com", eu: "https://api.eu.zenkraft.com" } as const;
type Region = keyof typeof BASE_URLS;

// Error codes that mean "temporary, try again" (see reference/errors.md).
const RETRYABLE_CODES = new Set([
  "carrier_timeout",
  "carrier_failed_connection",
  "carrier_http_exception",
  "carrier_label_generation_failed",
  "carrier_shipment_generation_failed",
  "request_timeout",
  "unexpected_exception",
]);

// GET /shipments pages: at most 100 items per page. Stop after this many pages.
const LOOKUP_PAGE_SIZE = 100;
const LOOKUP_MAX_PAGES = 10;

// Zenkraft stops a request after 150 s, so slow operations need a longer client timeout.
const FAST_MS = 30_000;
const CARRIER_MS = 90_000;
const SLOW_MS = 170_000;

type Json = Record<string, unknown>;

export class ZenkraftError extends Error {
  readonly code: string | null;
  readonly detail: unknown; // for logs only; not for end users
  readonly status: number | null; // null = no HTTP response (network/timeout)
  readonly requestId: string | null; // quote this to Zenkraft support

  constructor(
    code: string | null,
    message: string,
    detail: unknown = null,
    status: number | null = null,
    requestId: string | null = null,
  ) {
    super(`${code ?? "error"}: ${message}`);
    this.name = "ZenkraftError";
    this.code = code;
    this.detail = detail;
    this.status = status;
    this.requestId = requestId;
  }

  /** True when the outcome is temporary or unknown (network error, 5xx, retryable code). */
  get retryable(): boolean {
    if (this.status === null || this.status >= 500) return true;
    return this.code !== null && RETRYABLE_CODES.has(this.code);
  }
}

export interface ShipmentListItem {
  id: string;
  tracking_number: string;
  reference_number: string;
  carrier: string;
  status: string;
  created: string;
  is_return: boolean;
}

export class ZenkraftClient {
  private readonly apiKey: string;
  private readonly baseUrl: string;
  private readonly maxAttempts: number;
  readonly test: boolean;

  constructor(apiKey: string, region: Region = "us", test = true, maxAttempts = 3) {
    if (!Object.hasOwn(BASE_URLS, region)) {
      throw new Error(`Zenkraft region must be one of ${Object.keys(BASE_URLS).join(", ")}, got "${region}"`);
    }
    this.apiKey = apiKey;
    this.baseUrl = BASE_URLS[region];
    this.test = test;
    this.maxAttempts = maxAttempts;
  }

  static fromEnv(): ZenkraftClient {
    const key = process.env.ZENKRAFT_API_KEY;
    if (!key) throw new Error("ZENKRAFT_API_KEY is not set");
    const region = (process.env.ZENKRAFT_REGION ?? "us").trim().toLowerCase() as Region; // checked in the constructor
    return new ZenkraftClient(key, region, process.env.ZENKRAFT_TEST?.toLowerCase() !== "false");
  }

  // ---------- transport ----------

  /** One HTTP call, no retries. Throws ZenkraftError on any failure. */
  private async call<T>(method: string, path: string, body?: unknown, timeoutMs = FAST_MS): Promise<T> {
    let resp: Response;
    try {
      resp = await fetch(this.baseUrl + path, {
        method,
        headers: { zkkey: this.apiKey, "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: AbortSignal.timeout(timeoutMs),
      });
    } catch (err) {
      // Timeout or connection failure: the outcome is unknown.
      throw new ZenkraftError(null, `transport error: ${String(err)}`);
    }

    const requestId = resp.headers.get("X-Request-ID");
    let text: string;
    try {
      text = await resp.text(); // the timeout also covers reading the body
    } catch (err) {
      throw new ZenkraftError(
        null,
        `transport error while reading the response: ${String(err)}`,
        null,
        null,
        requestId,
      );
    }
    let data: unknown = null;
    try {
      data = text ? JSON.parse(text) : null;
    } catch {
      /* non-JSON body, e.g. from a proxy */
    }

    const error = (data as { error?: Json } | null)?.error;
    if (!resp.ok || error) {
      throw new ZenkraftError(
        (error?.code as string | undefined) ?? null,
        String(error?.message ?? text.slice(0, 200)),
        error?.detail ?? null,
        resp.status,
        requestId,
      );
    }
    return data as T;
  }

  /** Only for operations that are safe to repeat (reads, rate, track). */
  private async callWithRetry<T>(method: string, path: string, body?: unknown, timeoutMs = FAST_MS): Promise<T> {
    for (let attempt = 0; ; attempt++) {
      try {
        return await this.call<T>(method, path, body, timeoutMs);
      } catch (err) {
        if (!(err instanceof ZenkraftError) || !err.retryable || attempt >= this.maxAttempts - 1) throw err;
        await backoff(attempt);
      }
    }
  }

  // ---------- operations ----------

  /** Services, packaging, fields and label types for one carrier. Cache the result. */
  carrierMeta(carrierSlug: string): Promise<Json> {
    return this.callWithRetry("GET", `/meta/carrier/${encodeURIComponent(carrierSlug)}`);
  }

  async rate(shipment: Json): Promise<Json[]> {
    const res = await this.callWithRetry<{ rates: Json[] }>(
      "POST",
      "/rate",
      { shipment: { test: this.test, ...shipment } },
      CARRIER_MS,
    );
    return res.rates;
  }

  /**
   * Find a shipment whose reference number is exactly `reference`.
   * The API search is a substring match over tracking and reference numbers, newest first,
   * so read every page and keep only exact matches of the same type (outbound or return).
   */
  async findShipmentByReference(
    reference: string,
    shipmentType: "outbound" | "return" = "outbound",
  ): Promise<ShipmentListItem | null> {
    for (let page = 1; page <= LOOKUP_MAX_PAGES; page++) {
      const query = new URLSearchParams({
        tracking_number: reference,
        type: shipmentType,
        page_size: String(LOOKUP_PAGE_SIZE),
        page: String(page),
      });
      const res = await this.callWithRetry<{ shipments?: ShipmentListItem[] }>("GET", `/shipments?${query}`);
      const items = res.shipments ?? [];
      const found = items.find((s) => s.reference_number === reference && s.is_return === (shipmentType === "return"));
      if (found) return found;
      if (items.length < LOOKUP_PAGE_SIZE) return null;
    }
    return null;
  }

  /**
   * Create a shipment without creating duplicates on retry.
   * `reference` must be unique per parcel and saved by the caller *before* calling.
   * `referenceType` is a slug from the carrier's `references` meta (e.g. "reference_1").
   * Returns the /ship response, or `{ shipment: <found item>, recovered: true }` when an
   * earlier attempt turned out to have succeeded (labels may then need recovery).
   * Safe to call again with the same reference after an error or a crash: it looks the
   * reference up before the first POST and again after any unknown outcome.
   */
  async ship(shipment: Json, referenceType: string, reference: string): Promise<Json> {
    const shipmentType = String(shipment.type ?? "outbound").toLowerCase() === "return" ? "return" : "outbound";
    const others = ((shipment.references as Json[] | undefined) ?? []).filter((r) => r.value !== reference);
    const body = {
      shipment: { test: this.test, ...shipment, references: [{ type: referenceType, value: reference }, ...others] },
    };
    // A previous call (or process) may already have created it.
    const existing = await this.findShipmentByReference(reference, shipmentType);
    if (existing) return { shipment: existing, recovered: true };
    for (let attempt = 0; ; attempt++) {
      try {
        return await this.call<Json>("POST", "/ship", body, SLOW_MS);
      } catch (err) {
        if (!(err instanceof ZenkraftError) || !err.retryable) throw err;
        // Outcome unknown: the carrier may have created the label. Look before retrying,
        // and before giving up, so the caller never has to guess.
        for (const waitMs of [0, 5_000]) {
          await sleep(waitMs);
          const found = await this.findShipmentByReference(reference, shipmentType);
          if (found) return { shipment: found, recovered: true };
        }
        if (attempt >= this.maxAttempts - 1) throw err;
        await backoff(attempt);
      }
    }
  }

  track(shippingAccount: string, trackingNumber: string, refresh = false): Promise<Json> {
    const body = {
      track: { shipping_account: shippingAccount, tracking_number: trackingNumber, test: this.test, refresh },
    };
    return this.callWithRetry("POST", "/track", body, CARRIER_MS);
  }

  /** Not retried automatically: on an unknown outcome, check status with track() first. */
  cancel(shippingAccount: string, trackingNumber: string): Promise<Json> {
    const body = { cancel: { shipping_account: shippingAccount, tracking_number: trackingNumber, test: this.test } };
    return this.call("POST", "/cancel", body, SLOW_MS);
  }
}

/** Check X-Zenkraft-Hmac-SHA256 against the *raw* request body (before JSON parsing). */
export function verifyWebhookSignature(rawBody: Buffer, signatureHeader: string | undefined, apiKey: string): boolean {
  const expected = Buffer.from(createHmac("sha256", apiKey).update(rawBody).digest("base64"));
  const given = Buffer.from(signatureHeader ?? "");
  return given.length === expected.length && timingSafeEqual(given, expected);
}

/** Decode a base64 label (requested with include_base64_label: true) to bytes. */
export function decodeLabel(base64Label: string): Buffer {
  return Buffer.from(base64Label, "base64");
}

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

/** Exponential backoff with full jitter. */
function backoff(attempt: number, baseMs = 1_000, capMs = 30_000): Promise<void> {
  return sleep(Math.random() * Math.min(capMs, baseMs * 2 ** attempt));
}
