# zenkraftClient.ts

Save the code block below as `zenkraftClient.ts` in your project, then adapt it.
Generated from `template-src/typescript/zenkraftClient.ts` by `tools/build-templates.py`; do not edit by hand.

````typescript
/**
 * Zenkraft API client template for Node 20+ (built-in fetch and node:crypto, no runtime dependencies).
 *
 *   export ZENKRAFT_API_KEY=YOUR_API_KEY   # never hardcode or log the key
 *   export ZENKRAFT_REGION=us     # or "eu"
 *   export ZENKRAFT_TEST=true     # default; set "false" only for production
 *
 * Covers: configuration, test-mode enforcement, typed errors and classification, retries for repeatable operations,
 * a duplicate-safe ship() with reconciliation, shipBatch(), shipment lookup by reference, labels, and a
 * framework-agnostic webhook handler. Copy it into your project and adapt it; see README.md for guarantees.
 *
 * Only erasable TypeScript syntax is used (no enums, namespaces or parameter properties), so the file runs with
 * Node's built-in type stripping as well as with tsc.
 */
import { createHash, createHmac, timingSafeEqual } from "node:crypto";
import { mkdir, open } from "node:fs/promises";
import * as nodePath from "node:path";

// ---------------------------------------------------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------------------------------------------------

export const BASE_URLS = { us: "https://api.zenkraft.com", eu: "https://api.eu.zenkraft.com" } as const;
export type Region = keyof typeof BASE_URLS;

/** How an operation may be retried. Values are shared with the Python template. */
export const OperationKind = {
  READ: "read", // GET, /meta
  QUERY: "query", // rate, track (webhooks: false), validate_address, dopu, pickup availability
  REPEATABLE_WRITE: "repeatable_write", // webhook register/update, manifest create, PUT /track
  NON_IDEMPOTENT: "non_idempotent", // ship, cancel, pickup booking, returns, shipping account create, PATCH /ship
  ASYNC: "async", // manifest get while pending
} as const;
export type OperationKind = (typeof OperationKind)[keyof typeof OperationKind];

/** Timeout class per operation. Zenkraft stops a request at 150 s, so "slow" must be longer than that. */
export type TimeoutClass = "fast" | "carrier" | "slow";

export type ErrorCategory =
  | "authentication"
  | "account"
  | "validation"
  | "carrier_rejection"
  | "unsupported"
  | "carrier_temporary"
  | "carrier_throttling"
  | "infrastructure"
  | "pending"
  | "transport"
  | "invalid_response"
  | "unclassified";

const CATEGORY_BY_CODE: Readonly<Record<string, ErrorCategory>> = {
  missing_api_key: "authentication",
  wrong_api_key: "authentication",
  account_expired: "account",
  email_not_confirmed: "account",
  carrier_authentication: "account",
  schema_validation_error: "validation",
  schema_field_required: "validation",
  invalid_phone_number: "validation",
  api_exception: "validation",
  document_not_found: "validation",
  shipping_account_not_found: "validation",
  shipping_account_wrong_carrier: "validation",
  ship_date_past: "validation",
  ship_start_date_past: "validation",
  ship_end_date_past: "validation",
  rate_group_not_found: "validation",
  webhook_not_found: "validation",
  location_not_found: "validation",
  return_method_not_found: "validation",
  shipment_not_found: "validation",
  return_not_found: "validation",
  manifest_not_found: "validation",
  carrier_exception: "carrier_rejection",
  carrier_no_shipment_found: "carrier_rejection",
  carrier_shipment_is_closed: "carrier_rejection",
  carrier_no_manifest: "carrier_rejection",
  carrier_manifest_failed: "carrier_rejection",
  carrier_unsupported_method: "unsupported",
  carrier_method_not_supported: "unsupported",
  carrier_timeout: "carrier_temporary",
  carrier_failed_connection: "carrier_temporary",
  carrier_http_exception: "carrier_temporary",
  carrier_label_generation_failed: "carrier_temporary",
  carrier_shipment_generation_failed: "carrier_temporary",
  carrier_throttling: "carrier_throttling",
  request_timeout: "infrastructure",
  unexpected_exception: "infrastructure",
  carrier_large_manifest: "pending",
};

/** Categories that mean "the request itself was rejected; fix it, don't retry". */
const DEFINITE_CATEGORIES: ReadonlySet<ErrorCategory> = new Set<ErrorCategory>([
  "authentication",
  "account",
  "validation",
  "carrier_rejection",
  "unsupported",
  "unclassified",
]);

/** POST bodies that accept `test`, by path, with the wrapper keys that carry it. */
const TEST_MODE_WRAPPERS: Readonly<Record<string, readonly string[]>> = {
  "/rate": ["shipment"],
  "/ship": ["shipment"],
  "/track": ["track"],
  "/cancel": ["cancel"],
  "/pickup": ["pickup", "cancel"],
  "/pickup/availability": ["pickup_availability"],
  "/manifest": ["manifest"],
  "/dopu": ["dopu"],
  "/returns": ["return_methods"],
  // Verified: /validate_address and /returns/confirm (a list of return method ids) take no `test`.
};

const LOOKUP_PAGE_SIZE = 100;
const REDACTED = "[REDACTED]";
const SENSITIVE_KEYS: ReadonlySet<string> = new Set([
  "zkkey",
  "api_key",
  "apikey",
  "key",
  "password",
  "secret",
  "token",
  "authorization",
  "account_number",
  "meter_number",
]);
const INSPECT = Symbol.for("nodejs.util.inspect.custom");

// ---------------------------------------------------------------------------------------------------------------------
// Errors
// ---------------------------------------------------------------------------------------------------------------------

/** Base class. Messages never contain the API key, request bodies or the API's `detail` field. */
export class ZenkraftError extends Error {
  override name = "ZenkraftError";
  /** Classification used by the retry policy and by ship(). */
  get category(): ErrorCategory {
    return "unclassified";
  }
}

/** Bad configuration, invalid arguments, or a test-mode mismatch. Nothing was sent. */
export class ConfigurationError extends ZenkraftError {
  override name = "ConfigurationError";
}

/** The payload's `test` differs from the client's test mode. Nothing was sent. */
export class TestModeMismatchError extends ConfigurationError {
  override name = "TestModeMismatchError";
}

/** HTTP error response from Zenkraft (usually 400 with {"error": {code, message, detail}}). */
export class ApiError extends ZenkraftError {
  override name = "ApiError";
  readonly code: string | null;
  readonly status: number;
  readonly requestId: string | null;
  /** For logs only (may contain carrier output); never shown in the message. */
  readonly detail: unknown;
  /** Parsed Retry-After header in ms, if the response had one. */
  readonly retryAfterMs: number | null;
  readonly apiMessage: string;

  constructor(
    code: string | null,
    message: string,
    status: number,
    requestId: string | null,
    detail: unknown = null,
    retryAfterMs: number | null = null,
  ) {
    super(`${code ?? "error"}: ${message} (HTTP ${status}${requestId ? `, request id ${requestId}` : ""})`);
    this.code = code;
    this.apiMessage = message;
    this.status = status;
    this.requestId = requestId;
    this.detail = detail;
    this.retryAfterMs = retryAfterMs;
  }

  override get category(): ErrorCategory {
    return classify(this.code, this.status);
  }
}

/** No HTTP response (timeout, connection reset, body read failure). The outcome is unknown. */
export class TransportError extends ZenkraftError {
  override name = "TransportError";
  readonly requestId: string | null;
  constructor(message: string, requestId: string | null = null, options?: { cause?: unknown }) {
    super(message, options);
    this.requestId = requestId;
  }
  override get category(): ErrorCategory {
    return "transport";
  }
}

/** Unparseable or unexpected response: non-JSON, empty, wrong structure, 3xx, HTML 404/405. */
export class InvalidResponseError extends ZenkraftError {
  override name = "InvalidResponseError";
  readonly status: number | null;
  readonly requestId: string | null;
  constructor(message: string, status: number | null = null, requestId: string | null = null) {
    super(status === null ? message : `${message} (HTTP ${status}${requestId ? `, request id ${requestId}` : ""})`);
    this.status = status;
    this.requestId = requestId;
  }
  override get category(): ErrorCategory {
    return this.status !== null && this.status >= 500 ? "infrastructure" : "invalid_response";
  }
}

/** Map an error code and HTTP status to a category (see reference/errors.md). */
export function classify(code: string | null | undefined, status: number | null | undefined): ErrorCategory {
  if (typeof status === "number" && status >= 500) return "infrastructure";
  if (code === null || code === undefined) return "validation";
  return CATEGORY_BY_CODE[code] ?? "unclassified";
}

// ---------------------------------------------------------------------------------------------------------------------
// Small type guards (API data is validated before use; no unchecked casts)
// ---------------------------------------------------------------------------------------------------------------------

export type JsonObject = Record<string, unknown>;

export function isObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isOptionalString(value: unknown): value is string | null | undefined {
  return value === undefined || value === null || typeof value === "string";
}

function isIdLike(value: unknown): value is string | number {
  return (typeof value === "string" && value !== "") || (typeof value === "number" && Number.isFinite(value));
}

/** Item of GET /shipments. No test/production flag and no shipping account (see getShipment for that). */
export interface ShipmentItem {
  id: string;
  tracking_number: string | null;
  reference_number: string | null;
  carrier: string | null;
  status: string | null;
  created: string | null;
  is_return: boolean;
  [key: string]: unknown;
}

export function isShipmentItem(value: unknown): value is ShipmentItem {
  return (
    isObject(value) &&
    isIdLike(value["id"]) &&
    typeof value["is_return"] === "boolean" &&
    isOptionalString(value["tracking_number"]) &&
    isOptionalString(value["reference_number"]) &&
    isOptionalString(value["carrier"])
  );
}

/** Successful /ship result: {"shipment": {id or tracking_number, packages: [...] }}. */
export interface ShipResponse {
  shipment: JsonObject & { id?: string; tracking_number?: string; packages: unknown[] };
  [key: string]: unknown;
}

export function isShipResponse(value: unknown): value is ShipResponse {
  if (!isObject(value) || value["error"] !== undefined) return false;
  const shipment = value["shipment"];
  return (
    isObject(shipment) &&
    (isIdLike(shipment["id"]) ||
      (typeof shipment["tracking_number"] === "string" && shipment["tracking_number"] !== "")) &&
    Array.isArray(shipment["packages"])
  );
}

interface ErrorEnvelope {
  code: string | null;
  message: string;
  detail: unknown;
}

function readErrorEnvelope(value: unknown): ErrorEnvelope | null {
  if (!isObject(value)) return null;
  const error = value["error"];
  if (!isObject(error)) return null;
  const code = error["code"];
  if (code !== undefined && code !== null && typeof code !== "string") return null;
  const message = error["message"];
  return {
    code: code ?? null,
    message: typeof message === "string" ? message : "",
    detail: error["detail"] ?? null,
  };
}

// ---------------------------------------------------------------------------------------------------------------------
// Redaction and sleep helpers
// ---------------------------------------------------------------------------------------------------------------------

/** Deep copy of `value` with sensitive keys (zkkey, api_key, password, token, account_number, ...) masked. */
export function redact(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(redact);
  if (isObject(value)) {
    const out: JsonObject = {};
    for (const [k, v] of Object.entries(value)) out[k] = SENSITIVE_KEYS.has(k.toLowerCase()) ? REDACTED : redact(v);
    return out;
  }
  return value;
}

export type SleepFn = (ms: number, signal?: AbortSignal) => Promise<void>;
export type ClockFn = () => number;

function abortReason(signal: AbortSignal): unknown {
  return signal.reason ?? new DOMException("The operation was aborted.", "AbortError");
}

/** setTimeout-based sleep that rejects with the abort reason and clears its timer when `signal` aborts. */
export const defaultSleep: SleepFn = (ms, signal) =>
  new Promise<void>((resolve, reject) => {
    if (signal?.aborted) {
      reject(abortReason(signal));
      return;
    }
    const onAbort = (): void => {
      clearTimeout(timer);
      reject(abortReason(signal as AbortSignal));
    };
    const timer = setTimeout(
      () => {
        signal?.removeEventListener("abort", onAbort);
        resolve();
      },
      Math.max(0, ms),
    );
    signal?.addEventListener("abort", onAbort, { once: true });
  });

function parseRetryAfter(header: string | null, nowMs: number): number | null {
  if (header === null || header.trim() === "") return null;
  const trimmed = header.trim();
  if (/^\d+$/.test(trimmed)) return Number(trimmed) * 1000;
  const date = Date.parse(trimmed);
  return Number.isNaN(date) ? null : Math.max(0, date - nowMs);
}

// ---------------------------------------------------------------------------------------------------------------------
// Configuration
// ---------------------------------------------------------------------------------------------------------------------

export interface Timeouts {
  fastMs: number;
  carrierMs: number;
  slowMs: number;
}

export interface RetryConfig {
  /** Total attempts for retryable errors, 1..10. */
  maxAttempts: number;
  baseDelayMs: number;
  maxDelayMs: number;
  /** Overall deadline for one operation, including retries and backoff. */
  deadlineMs: number;
  /** carrier_throttling: longer base delay and its own retry budget. */
  throttleBaseDelayMs: number;
  throttleMaxRetries: number;
}

export const DEFAULT_TIMEOUTS: Readonly<Timeouts> = { fastMs: 30_000, carrierMs: 90_000, slowMs: 170_000 };
export const DEFAULT_RETRY: Readonly<RetryConfig> = {
  maxAttempts: 3,
  baseDelayMs: 1_000,
  maxDelayMs: 30_000,
  deadlineMs: 300_000,
  throttleBaseDelayMs: 30_000,
  throttleMaxRetries: 2,
};

export interface RequestLogInfo {
  method: string;
  path: string;
  attempt: number;
}

export interface ResponseLogInfo extends RequestLogInfo {
  /** null when there was no HTTP response. */
  status: number | null;
  requestId: string | null;
  durationMs: number;
}

export interface ZenkraftClientOptions {
  apiKey: string;
  region?: string;
  /** Carrier test mode. Default true; production requires an explicit false. */
  test?: boolean;
  timeouts?: Partial<Timeouts>;
  retry?: Partial<RetryConfig>;
  /** Hosts downloadLabel() accepts. Default: the client's API host. */
  labelHosts?: readonly string[];
  /** TTL of the in-memory carrierMeta() cache. Default 1 hour. */
  metaCacheTtlMs?: number;
  /** Logging hooks. They receive method, path, status, request id and duration; never bodies or headers. */
  onRequest?: (info: RequestLogInfo) => void;
  onResponse?: (info: ResponseLogInfo) => void;
  /** Injectable for tests. Defaults: globalThis.fetch (resolved per call), setTimeout sleep, performance.now. */
  fetch?: typeof fetch;
  sleep?: SleepFn;
  clock?: ClockFn;
  random?: () => number;
}

export interface CallOptions {
  /** Caller cancellation; aborts the in-flight request and any backoff or reconcile sleep. */
  signal?: AbortSignal;
}

export interface RequestOptions extends CallOptions {
  json?: unknown;
  params?: Record<string, string | number | boolean | undefined>;
  kind?: OperationKind;
  timeout?: TimeoutClass | number;
}

function parseRegion(region: unknown): Region {
  const value = typeof region === "string" ? region.trim().toLowerCase() : "";
  if (value === "us" || value === "eu") return value;
  throw new ConfigurationError(`Zenkraft region must be "us" or "eu"`);
}

function parseTestEnv(raw: string | undefined): boolean {
  if (raw === undefined) return true;
  const value = raw.trim().toLowerCase();
  if (value === "true" || value === "1") return true;
  if (value === "false" || value === "0") return false;
  throw new ConfigurationError(`ZENKRAFT_TEST must be "true", "1", "false" or "0"`);
}

function validateRetry(retry: RetryConfig): void {
  const finite = (n: number): boolean => typeof n === "number" && Number.isFinite(n);
  if (!Number.isInteger(retry.maxAttempts) || retry.maxAttempts < 1 || retry.maxAttempts > 10) {
    throw new ConfigurationError("retry.maxAttempts must be an integer from 1 to 10");
  }
  if (!finite(retry.baseDelayMs) || retry.baseDelayMs <= 0)
    throw new ConfigurationError("retry.baseDelayMs must be > 0");
  if (!finite(retry.maxDelayMs) || retry.maxDelayMs < retry.baseDelayMs) {
    throw new ConfigurationError("retry.maxDelayMs must be >= retry.baseDelayMs");
  }
  if (!finite(retry.deadlineMs) || retry.deadlineMs <= 0) throw new ConfigurationError("retry.deadlineMs must be > 0");
  if (!finite(retry.throttleBaseDelayMs) || retry.throttleBaseDelayMs <= 0) {
    throw new ConfigurationError("retry.throttleBaseDelayMs must be > 0");
  }
  if (!Number.isInteger(retry.throttleMaxRetries) || retry.throttleMaxRetries < 0 || retry.throttleMaxRetries > 10) {
    throw new ConfigurationError("retry.throttleMaxRetries must be an integer from 0 to 10");
  }
}

function validateTimeouts(timeouts: Timeouts): void {
  for (const [name, value] of Object.entries(timeouts)) {
    if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) {
      throw new ConfigurationError(`timeouts.${name} must be > 0`);
    }
  }
}

// ---------------------------------------------------------------------------------------------------------------------
// Lookup and ship types
// ---------------------------------------------------------------------------------------------------------------------

export type LookupStatus = "found" | "not_found" | "multiple" | "incomplete" | "failed";

export interface LookupResult {
  status: LookupStatus;
  /** Exact matches (after carrier and shipping-account filters). */
  matches: ShipmentItem[];
  /** The single match when status is "found". */
  shipment: ShipmentItem | null;
  error: ZenkraftError | null;
  pagesRead: number;
}

export interface LookupOptions extends CallOptions {
  shipmentType?: "outbound" | "return";
  carrier?: string;
  shippingAccountId?: string | number;
  maxPages?: number;
}

export type ShipStatus = "created" | "recovered" | "unknown_outcome" | "requires_reconciliation" | "failed";

export interface ShipResult {
  status: ShipStatus;
  reference: string;
  /** /ship response when status is "created". */
  response: ShipResponse | null;
  /** Shipment list item when status is "recovered". */
  shipment: ShipmentItem | null;
  /** Exact matches when status is "requires_reconciliation" (or partial matches from an incomplete lookup). */
  matches: ShipmentItem[];
  /** False for recovered shipments: list items carry no labels and labels generally cannot be re-fetched. */
  labelsAvailable: boolean;
  /** Number of POST /ship calls made for this reference in this call. */
  attempts: number;
  /** Last error seen (messages never contain secrets). */
  lastError: ZenkraftError | null;
  /** Batch only: the definite per-item error when status is "failed". */
  error: ApiError | null;
  requestId: string | null;
}

export interface ShipPolicy {
  /** Look the reference up before the first POST (detects an earlier attempt). Default true. */
  lookupBeforeCreate: boolean;
  /** Delays between reconciliation lookups after an unknown outcome. Default [2 s, 5 s, 15 s, 30 s]. */
  reconcileDelaysMs: readonly number[];
  /** Stop reconciling after this long. Default 120 s. */
  reconcileDeadlineMs: number;
  /** Opt-in: POST again after an unknown outcome, only when the final lookup is a complete "not_found". */
  resubmitIfNotFound: boolean;
  maxResubmits: number;
  lookupMaxPages: number;
}

export const DEFAULT_SHIP_POLICY: Readonly<ShipPolicy> = {
  lookupBeforeCreate: true,
  reconcileDelaysMs: [2_000, 5_000, 15_000, 30_000],
  reconcileDeadlineMs: 120_000,
  resubmitIfNotFound: false,
  maxResubmits: 1,
  lookupMaxPages: 10,
};

export interface ShipOptions extends CallOptions {
  /** Unique client reference for this parcel; persist it before calling ship(). */
  reference: string;
  /** Reference type slug from the carrier's `references` meta, e.g. "reference_1". */
  referenceType: string;
  policy?: Partial<ShipPolicy>;
}

export interface ShipBatchItem {
  shipment: JsonObject;
  reference: string;
  referenceType: string;
}

export interface ManifestPending {
  pending: true;
  manifestId: string | null;
  requestId: string | null;
}

export interface ManifestReady {
  pending: false;
  manifest: JsonObject;
}

interface Target {
  reference: string;
  shipmentType: "outbound" | "return";
  carrier: string | undefined;
  shippingAccountId: string | undefined;
}

type PostOutcome =
  | { kind: "created"; response: ShipResponse; requestId: string | null }
  | { kind: "unknown"; error: ZenkraftError; requestId: string | null };

// ---------------------------------------------------------------------------------------------------------------------
// Client
// ---------------------------------------------------------------------------------------------------------------------

export class ZenkraftClient {
  readonly #apiKey: string;
  readonly region: Region;
  readonly baseUrl: string;
  readonly test: boolean;
  readonly #timeouts: Timeouts;
  readonly #retry: RetryConfig;
  readonly #labelHosts: readonly string[];
  readonly #metaTtlMs: number;
  readonly #metaCache = new Map<string, { expires: number; value: JsonObject }>();
  readonly #fetch: typeof fetch | undefined;
  readonly #sleep: SleepFn;
  readonly #clock: ClockFn;
  readonly #random: () => number;
  readonly #onRequest: ((info: RequestLogInfo) => void) | undefined;
  readonly #onResponse: ((info: ResponseLogInfo) => void) | undefined;

  constructor(options: ZenkraftClientOptions) {
    const apiKey = typeof options.apiKey === "string" ? options.apiKey.trim() : "";
    if (apiKey === "") throw new ConfigurationError("Zenkraft API key is missing or empty");
    if (options.test !== undefined && typeof options.test !== "boolean") {
      throw new ConfigurationError("test must be a boolean");
    }
    this.#apiKey = apiKey;
    this.region = parseRegion(options.region ?? "us");
    this.baseUrl = BASE_URLS[this.region];
    this.test = options.test ?? true;
    this.#timeouts = { ...DEFAULT_TIMEOUTS, ...options.timeouts };
    validateTimeouts(this.#timeouts);
    this.#retry = { ...DEFAULT_RETRY, ...options.retry };
    validateRetry(this.#retry);
    this.#labelHosts = options.labelHosts ?? [new URL(this.baseUrl).host];
    this.#metaTtlMs = options.metaCacheTtlMs ?? 3_600_000;
    this.#fetch = options.fetch;
    this.#sleep = options.sleep ?? defaultSleep;
    this.#clock = options.clock ?? (() => performance.now());
    this.#random = options.random ?? Math.random;
    this.#onRequest = options.onRequest;
    this.#onResponse = options.onResponse;
  }

  /** ZENKRAFT_API_KEY (required), ZENKRAFT_REGION (us|eu, default us), ZENKRAFT_TEST (default true). */
  static fromEnv(
    env: Record<string, string | undefined> = process.env,
    overrides: Omit<ZenkraftClientOptions, "apiKey" | "region" | "test"> = {},
  ): ZenkraftClient {
    return new ZenkraftClient({
      ...overrides,
      apiKey: env["ZENKRAFT_API_KEY"] ?? "",
      region: env["ZENKRAFT_REGION"] ?? "us",
      test: parseTestEnv(env["ZENKRAFT_TEST"]),
    });
  }

  toJSON(): JsonObject {
    return { region: this.region, baseUrl: this.baseUrl, test: this.test, apiKey: REDACTED };
  }

  [INSPECT](): string {
    return `ZenkraftClient { region: '${this.region}', test: ${this.test}, apiKey: '${REDACTED}' }`;
  }

  toString(): string {
    return this[INSPECT]();
  }

  // ---------- transport ----------

  /**
   * Generic call for endpoints without a helper (returns, pickup booking, locations, PATCH /ship, PUT /track...).
   * Retries only when `kind` allows it. Sets `test` on POST bodies that support it.
   */
  async request(method: string, path: string, options: RequestOptions = {}): Promise<unknown> {
    const kind = options.kind ?? (method.toUpperCase() === "GET" ? OperationKind.READ : OperationKind.NON_IDEMPOTENT);
    const body = options.json === undefined ? undefined : this.#withTestMode(method, path, options.json);
    const { data } = await this.#call(method, path, kind, this.#timeoutFor(options.timeout ?? "carrier"), {
      body,
      params: options.params,
      signal: options.signal,
    });
    return data;
  }

  #timeoutFor(timeout: TimeoutClass | number): number {
    if (typeof timeout === "number") return timeout;
    return timeout === "fast"
      ? this.#timeouts.fastMs
      : timeout === "carrier"
        ? this.#timeouts.carrierMs
        : this.#timeouts.slowMs;
  }

  /** Copy `body` with `test` set on each wrapper object that supports it. Throws on a mismatch; nothing is sent. */
  #withTestMode(method: string, path: string, body: unknown): unknown {
    const wrappers = method.toUpperCase() === "POST" ? TEST_MODE_WRAPPERS[path] : undefined;
    if (wrappers === undefined) return body;
    const apply = (item: unknown): unknown => {
      if (!isObject(item)) return item;
      const out: JsonObject = { ...item };
      for (const key of wrappers) {
        const inner = out[key];
        if (!isObject(inner)) continue;
        if (inner["test"] !== undefined && inner["test"] !== this.test) {
          throw new TestModeMismatchError(
            `payload ${key}.test=${String(inner["test"])} differs from the client's test mode (${String(this.test)})`,
          );
        }
        out[key] = { ...inner, test: this.test };
      }
      return out;
    };
    return Array.isArray(body) ? body.map(apply) : apply(body);
  }

  /** One HTTP exchange, no retries. Resolves only for a 2xx JSON response. */
  async #send(
    method: string,
    path: string,
    timeoutMs: number,
    attempt: number,
    init: { body?: unknown; params?: RequestOptions["params"] | undefined; signal?: AbortSignal | undefined },
  ): Promise<{ data: unknown; status: number; requestId: string | null }> {
    const url = new URL(this.baseUrl + path);
    for (const [k, v] of Object.entries(init.params ?? {})) if (v !== undefined) url.searchParams.set(k, String(v));
    const timeoutSignal = AbortSignal.timeout(Math.max(1, Math.floor(timeoutMs)));
    const signal = init.signal ? AbortSignal.any([timeoutSignal, init.signal]) : timeoutSignal;
    const headers: Record<string, string> = { zkkey: this.#apiKey, Accept: "application/json" };
    if (init.body !== undefined) headers["Content-Type"] = "application/json";
    const started = this.#clock();
    const log = (status: number | null, requestId: string | null): void =>
      this.#onResponse?.({ method, path, attempt, status, requestId, durationMs: this.#clock() - started });
    this.#onRequest?.({ method, path, attempt });

    const fetchFn = this.#fetch ?? globalThis.fetch;
    let response: Response;
    try {
      response = await fetchFn(url, {
        method,
        headers,
        body: init.body === undefined ? null : JSON.stringify(init.body),
        redirect: "manual",
        signal,
      });
    } catch (err) {
      log(null, null);
      if (init.signal?.aborted) throw abortReason(init.signal);
      throw new TransportError(
        timeoutSignal.aborted ? `request timed out after ${timeoutMs} ms` : `network error (${errorName(err)})`,
        null,
        { cause: err },
      );
    }

    const status = response.status;
    const requestId = response.headers.get("x-request-id");
    if (response.type === "opaqueredirect" || (status >= 300 && status < 400)) {
      log(status, requestId);
      await response.body?.cancel().catch(() => undefined);
      throw new InvalidResponseError("unexpected redirect from the API", status, requestId);
    }

    let text: string;
    try {
      text = await response.text(); // covered by the same timeout/abort signal
    } catch (err) {
      log(status, requestId);
      if (init.signal?.aborted) throw abortReason(init.signal);
      throw new TransportError(`failed reading the response body (${errorName(err)})`, requestId, { cause: err });
    }
    log(status, requestId);

    let data: unknown = undefined;
    let parsed = false;
    if (text.trim() !== "") {
      try {
        data = JSON.parse(text);
        parsed = true;
      } catch {
        parsed = false;
      }
    }
    const envelope = parsed ? readErrorEnvelope(data) : null;
    const retryAfterMs = parseRetryAfter(response.headers.get("retry-after"), Date.now());

    if (envelope) {
      throw new ApiError(envelope.code, envelope.message, status, requestId, envelope.detail, retryAfterMs);
    }
    if (status >= 500) {
      throw new InvalidResponseError(`server error without an error envelope`, status, requestId);
    }
    if (status >= 400) {
      // /meta with an unknown carrier answers 404 {"message": ...}; HTML 404/405 means an unknown route or method.
      if (parsed && isObject(data) && typeof data["message"] === "string") {
        throw new ApiError(null, data["message"], status, requestId, null, retryAfterMs);
      }
      throw new InvalidResponseError(parsed ? "unexpected error body" : "non-JSON error response", status, requestId);
    }
    if (status < 200 || !parsed) {
      throw new InvalidResponseError(
        text.trim() === "" ? "empty response body" : "non-JSON response",
        status,
        requestId,
      );
    }
    return { data, status, requestId };
  }

  /** Send with the retry policy of `kind`, under one overall deadline. */
  async #call(
    method: string,
    path: string,
    kind: OperationKind,
    timeoutMs: number,
    init: { body?: unknown; params?: RequestOptions["params"] | undefined; signal?: AbortSignal | undefined },
  ): Promise<{ data: unknown; requestId: string | null }> {
    const retry = this.#retry;
    const deadline = this.#clock() + retry.deadlineMs;
    let attempts = 0;
    let throttleRetries = 0;
    for (;;) {
      if (init.signal?.aborted) throw abortReason(init.signal);
      const remaining = deadline - this.#clock();
      if (remaining <= 0) throw new TransportError(`operation deadline of ${retry.deadlineMs} ms exceeded`);
      attempts++;
      try {
        const { data, requestId } = await this.#send(method, path, Math.min(timeoutMs, remaining), attempts, init);
        return { data, requestId };
      } catch (err) {
        if (!(err instanceof ZenkraftError)) throw err; // caller abort or programming error
        if (!isRetryable(err, kind)) throw err;
        let delay: number;
        if (err.category === "carrier_throttling") {
          throttleRetries++;
          if (throttleRetries > retry.throttleMaxRetries) throw err;
          const retryAfter = err instanceof ApiError ? err.retryAfterMs : null;
          const exp = retry.throttleBaseDelayMs * 2 ** (throttleRetries - 1);
          delay = retryAfter ?? exp / 2 + this.#random() * (exp / 2);
        } else {
          if (attempts >= retry.maxAttempts) throw err;
          delay = this.#random() * Math.min(retry.maxDelayMs, retry.baseDelayMs * 2 ** (attempts - 1));
        }
        if (this.#clock() + delay >= deadline) throw err;
        await this.#sleep(delay, init.signal);
      }
    }
  }

  // ---------- simple operations ----------

  async listShippingAccounts(options: CallOptions = {}): Promise<unknown[]> {
    // Response: an array of {"shipping_account": {...}} (verified).
    const { data, requestId } = await this.#call("GET", "/shippingaccount", "read", this.#timeouts.fastMs, options);
    if (!Array.isArray(data)) throw new InvalidResponseError("expected an array of shipping accounts", 200, requestId);
    return data;
  }

  /** Carrier meta, cached in memory per (region, slug) for metaCacheTtlMs. */
  async carrierMeta(slug: string, options: CallOptions & { bypassCache?: boolean } = {}): Promise<JsonObject> {
    const cacheKey = `${this.region}:${slug}`;
    const cached = this.#metaCache.get(cacheKey);
    if (!options.bypassCache && cached && cached.expires > this.#clock()) return cached.value;
    const path = `/meta/carrier/${encodeURIComponent(slug)}`;
    const { data, requestId } = await this.#call("GET", path, "read", this.#timeouts.fastMs, options);
    if (!isObject(data)) throw new InvalidResponseError("expected a carrier meta object", 200, requestId);
    this.#metaCache.set(cacheKey, { expires: this.#clock() + this.#metaTtlMs, value: data });
    return data;
  }

  async rate(shipment: JsonObject, options: CallOptions = {}): Promise<JsonObject[]> {
    const body = this.#withTestMode("POST", "/rate", { shipment });
    const { data, requestId } = await this.#call("POST", "/rate", "query", this.#timeouts.carrierMs, {
      ...options,
      body,
    });
    const rates = isObject(data) ? data["rates"] : undefined;
    if (!Array.isArray(rates) || !rates.every(isObject)) {
      throw new InvalidResponseError("expected {rates: [...]}", 200, requestId);
    }
    return rates;
  }

  async getShipment(id: string, options: CallOptions = {}): Promise<JsonObject> {
    const path = `/shipments/${encodeURIComponent(id)}`;
    const { data, requestId } = await this.#call("GET", path, "read", this.#timeouts.fastMs, options);
    if (!isObject(data) || !isIdLike(data["id"])) throw new InvalidResponseError("expected a shipment", 200, requestId);
    return data;
  }

  /** One-off tracking by default (webhooks: false). subscribe=true also subscribes the number to your webhooks. */
  async track(
    shippingAccount: string,
    trackingNumber: string,
    options: CallOptions & { subscribe?: boolean; refresh?: boolean } = {},
  ): Promise<JsonObject> {
    const subscribe = options.subscribe ?? false;
    const body = this.#withTestMode("POST", "/track", {
      track: {
        shipping_account: shippingAccount,
        tracking_number: trackingNumber,
        refresh: options.refresh ?? false,
        webhooks: subscribe,
      },
    });
    const kind = subscribe ? "repeatable_write" : "query";
    const { data, requestId } = await this.#call("POST", "/track", kind, this.#timeouts.carrierMs, {
      ...options,
      body,
    });
    if (!isObject(data)) throw new InvalidResponseError("expected a tracking object", 200, requestId);
    return data;
  }

  /** Never retried. On TransportError/5xx the outcome is unknown: check with track() before cancelling again. */
  async cancel(shippingAccount: string, trackingNumber: string, options: CallOptions = {}): Promise<JsonObject> {
    const body = this.#withTestMode("POST", "/cancel", {
      cancel: { shipping_account: shippingAccount, tracking_number: trackingNumber },
    });
    const { data, requestId } = await this.#call("POST", "/cancel", "non_idempotent", this.#timeouts.slowMs, {
      ...options,
      body,
    });
    if (!isObject(data)) throw new InvalidResponseError("expected an object", 200, requestId);
    return data;
  }

  async validateAddress(validate: JsonObject, options: CallOptions = {}): Promise<JsonObject> {
    const body = { validate };
    const { data, requestId } = await this.#call("POST", "/validate_address", "query", this.#timeouts.carrierMs, {
      ...options,
      body,
    });
    if (!isObject(data) || !isObject(data["address"])) {
      throw new InvalidResponseError("expected {address: {...}}", 200, requestId);
    }
    return data;
  }

  async pickupAvailability(pickupAvailability: JsonObject, options: CallOptions = {}): Promise<JsonObject> {
    const body = this.#withTestMode("POST", "/pickup/availability", { pickup_availability: pickupAvailability });
    const { data, requestId } = await this.#call("POST", "/pickup/availability", "query", this.#timeouts.carrierMs, {
      ...options,
      body,
    });
    if (!isObject(data)) throw new InvalidResponseError("expected an object", 200, requestId);
    return data;
  }

  /** Repeatable: the same tracking-number set returns the existing manifest. Large manifests come back pending. */
  async createManifest(
    shippingAccount: string,
    trackingNumbers: readonly string[],
    options: CallOptions = {},
  ): Promise<ManifestReady | ManifestPending> {
    const body = this.#withTestMode("POST", "/manifest", {
      manifest: { shipping_account: shippingAccount, tracking_numbers: [...trackingNumbers] },
    });
    return this.#manifestCall("POST", "/manifest", "repeatable_write", { ...options, body });
  }

  /** Poll a pending manifest. May report pending again (carrier_large_manifest); poll slowly. */
  async getManifest(manifestId: string, options: CallOptions = {}): Promise<ManifestReady | ManifestPending> {
    return this.#manifestCall("GET", `/manifest/${encodeURIComponent(manifestId)}`, "async", options);
  }

  async #manifestCall(
    method: string,
    path: string,
    kind: OperationKind,
    init: { body?: unknown; signal?: AbortSignal | undefined },
  ): Promise<ManifestReady | ManifestPending> {
    try {
      const { data, requestId } = await this.#call(method, path, kind, this.#timeouts.slowMs, init);
      if (!isObject(data) || !isObject(data["manifest"])) {
        throw new InvalidResponseError("expected {manifest: {...}}", 200, requestId);
      }
      return { pending: false, manifest: data["manifest"] };
    } catch (err) {
      if (err instanceof ApiError && err.code === "carrier_large_manifest") {
        const id = isIdLike(err.detail) ? String(err.detail) : null;
        return { pending: true, manifestId: id, requestId: err.requestId };
      }
      throw err;
    }
  }

  async listWebhooks(options: CallOptions = {}): Promise<JsonObject[]> {
    const { data, requestId } = await this.#call("GET", "/webhook", "read", this.#timeouts.fastMs, options);
    const hooks = isObject(data) ? data["webhooks"] : undefined;
    if (!Array.isArray(hooks) || !hooks.every(isObject)) {
      throw new InvalidResponseError("expected {webhooks: [...]}", 200, requestId);
    }
    return hooks;
  }

  /** Deduped by Zenkraft on callback + shipping account, so safe to run at deploy time. */
  async registerWebhook(webhook: JsonObject, options: CallOptions = {}): Promise<JsonObject> {
    const accountId = webhook["shipping_account_id"];
    if (accountId !== undefined && accountId !== null && !Number.isSafeInteger(accountId)) {
      throw new ConfigurationError("webhook.shipping_account_id must be an integer");
    }
    const { data, requestId } = await this.#call("POST", "/webhook", "repeatable_write", this.#timeouts.fastMs, {
      ...options,
      body: { webhook },
    });
    const hook = isObject(data) ? data["webhook"] : undefined;
    if (!isObject(hook) || !isIdLike(hook["id"])) {
      throw new InvalidResponseError("expected {webhook: {id, ...}}", 200, requestId);
    }
    return hook;
  }

  async deleteWebhook(id: string, options: CallOptions = {}): Promise<unknown> {
    const path = `/webhook/${encodeURIComponent(id)}`;
    const { data } = await this.#call("DELETE", path, "repeatable_write", this.#timeouts.fastMs, options);
    return data;
  }

  /** downloadLabel() restricted to this client's label hosts (default: its API host). Never sends zkkey. */
  downloadLabel(url: string, options: Omit<DownloadLabelOptions, "allowedHosts" | "fetch"> = {}): Promise<Buffer> {
    return downloadLabel(url, {
      ...options,
      allowedHosts: this.#labelHosts,
      ...(this.#fetch ? { fetch: this.#fetch } : {}),
    });
  }

  // ---------- lookup ----------

  /**
   * Find shipments whose reference_number equals `reference` exactly (GET /shipments is a substring search).
   * "not_found" is NOT proof of absence: the list can show a tracking-cache reference instead of the one sent.
   */
  async findShipmentsByReference(reference: string, options: LookupOptions = {}): Promise<LookupResult> {
    const shipmentType = options.shipmentType ?? "outbound";
    const maxPages = options.maxPages ?? 10;
    if (reference.trim() === "") throw new ConfigurationError("reference must not be empty");
    if (!Number.isInteger(maxPages) || maxPages < 1) throw new ConfigurationError("maxPages must be >= 1");
    const signal = options.signal;
    let pagesRead = 0;
    const matches: ShipmentItem[] = [];
    const result = (status: LookupStatus, error: ZenkraftError | null = null): LookupResult => ({
      status,
      matches,
      shipment: status === "found" ? (matches[0] ?? null) : null,
      error,
      pagesRead,
    });
    try {
      let complete = false;
      for (let page = 1; page <= maxPages; page++) {
        const { data, requestId } = await this.#call("GET", "/shipments", "read", this.#timeouts.fastMs, {
          params: { tracking_number: reference, type: shipmentType, page, page_size: LOOKUP_PAGE_SIZE },
          signal,
        });
        pagesRead++;
        const items = isObject(data) ? data["shipments"] : undefined;
        if (!Array.isArray(items) || !items.every(isShipmentItem)) {
          throw new InvalidResponseError("expected {shipments: [ShipmentItem]}", 200, requestId);
        }
        for (const item of items) {
          if (item.reference_number !== reference) continue;
          if (item.is_return !== (shipmentType === "return")) continue;
          if (options.carrier !== undefined && item.carrier !== options.carrier) continue;
          matches.push(item);
        }
        if (items.length < LOOKUP_PAGE_SIZE) {
          complete = true;
          break;
        }
      }
      if (options.shippingAccountId !== undefined && matches.length > 0) {
        const wanted = String(options.shippingAccountId);
        const kept: ShipmentItem[] = [];
        for (const item of matches) {
          const details = await this.getShipment(String(item.id), { ...(signal ? { signal } : {}) });
          const account = details["shipping_account_id"];
          if (!isIdLike(account)) throw new InvalidResponseError("shipment details without shipping_account_id");
          if (String(account) === wanted) kept.push(item);
        }
        matches.splice(0, matches.length, ...kept);
      }
      if (!complete) return result("incomplete");
      return result(matches.length === 0 ? "not_found" : matches.length === 1 ? "found" : "multiple");
    } catch (err) {
      if (err instanceof ZenkraftError) return result("failed", err);
      throw err;
    }
  }

  // ---------- ship ----------

  /**
   * Create one shipment without creating duplicates. Never throws for an unknown outcome: check result.status.
   * Throws ApiError for definite request errors and ConfigurationError for bad input (nothing sent).
   * Run it in a background job: a single /ship can take up to ~150 s, plus reconciliation.
   */
  async ship(shipment: JsonObject, options: ShipOptions): Promise<ShipResult> {
    const policy = this.#policy(options.policy);
    const target = this.#target(shipment, options.reference);
    const body = this.#shipBody(shipment, options.reference, options.referenceType);
    const signal = options.signal;
    let attempts = 0;
    let lastError: ZenkraftError | null = null;
    let requestId: string | null = null;
    const make = (status: ShipStatus, extra: Partial<ShipResult> = {}): ShipResult => ({
      ...emptyResult(target.reference, status),
      attempts,
      lastError,
      requestId,
      ...extra,
    });

    try {
      if (policy.lookupBeforeCreate) {
        const lookup = await this.#lookup(target, policy, signal);
        if (lookup.status === "found") return make("recovered", { shipment: lookup.shipment, matches: lookup.matches });
        if (lookup.status === "multiple") return make("requires_reconciliation", { matches: lookup.matches });
        if (lookup.status !== "not_found") {
          // Cannot rule out an earlier attempt: do not POST.
          lastError = lookup.error;
          return make("unknown_outcome", { matches: lookup.matches });
        }
      }
      for (let resubmits = 0; ; resubmits++) {
        attempts++;
        const outcome = await this.#postShip(body, signal);
        requestId = outcome.requestId;
        if (outcome.kind === "created") {
          return make("created", { response: outcome.response, labelsAvailable: true });
        }
        lastError = outcome.error;
        const lookup = await this.#reconcile([target], policy, signal);
        const final = lookup[0] ?? null;
        if (final?.status === "found") return make("recovered", { shipment: final.shipment, matches: final.matches });
        if (final?.status === "multiple") return make("requires_reconciliation", { matches: final.matches });
        if (final?.error) lastError = final.error;
        const mayResubmit =
          policy.resubmitIfNotFound && final?.status === "not_found" && resubmits < policy.maxResubmits;
        if (!mayResubmit) return make("unknown_outcome", { matches: final?.matches ?? [] });
      }
    } catch (err) {
      if (signal?.aborted && !(err instanceof ApiError)) {
        lastError = new TransportError("aborted by the caller; the outcome is unknown", requestId, { cause: err });
        return make("unknown_outcome");
      }
      throw err;
    }
  }

  /**
   * POST /ship with an array (2+ items). Results are in input order. Never resubmits the batch: items with an
   * unknown outcome are reconciled one by one by reference. Definite per-item errors give status "failed".
   * Does not look references up before posting; use ship() when re-running a reference that may exist.
   */
  async shipBatch(
    items: readonly ShipBatchItem[],
    options: CallOptions & { policy?: Partial<ShipPolicy> } = {},
  ): Promise<ShipResult[]> {
    if (!Array.isArray(items) || items.length < 2) throw new ConfigurationError("shipBatch needs at least 2 items");
    const policy = this.#policy(options.policy);
    const targets = items.map((item) => this.#target(item.shipment, item.reference));
    const seen = new Set<string>();
    for (const t of targets) {
      const key = `${t.shipmentType}:${t.reference}`;
      if (seen.has(key)) throw new ConfigurationError("each batch item needs a unique reference");
      seen.add(key);
    }
    const body = items.map((item) => this.#shipBody(item.shipment, item.reference, item.referenceType));
    const signal = options.signal;
    const results: ShipResult[] = targets.map((t) => ({ ...emptyResult(t.reference, "unknown_outcome"), attempts: 1 }));
    const pending: number[] = [];

    try {
      let data: unknown;
      let requestId: string | null = null;
      try {
        ({ data, requestId } = await this.#call("POST", "/ship", "non_idempotent", this.#timeouts.slowMs, {
          body,
          signal,
        }));
      } catch (err) {
        if (err instanceof ZenkraftError && DEFINITE_CATEGORIES.has(err.category)) throw err;
        if (!(err instanceof ZenkraftError)) throw err;
        data = undefined;
        for (const r of results) r.lastError = err;
      }
      for (const r of results) r.requestId = requestId;
      if (data === undefined) {
        pending.push(...results.map((_, i) => i));
      } else if (!Array.isArray(data) || data.length !== items.length) {
        const err = new InvalidResponseError("batch response does not match the request", 200, requestId);
        for (const r of results) r.lastError = err;
        pending.push(...results.map((_, i) => i));
      } else {
        data.forEach((itemData: unknown, i) => {
          const r = results[i] as ShipResult;
          const envelope = readErrorEnvelope(itemData);
          if (envelope) {
            const err = new ApiError(envelope.code, envelope.message, 200, requestId, envelope.detail);
            if (DEFINITE_CATEGORIES.has(err.category)) {
              Object.assign(r, { status: "failed", error: err, lastError: err });
            } else {
              r.lastError = err;
              pending.push(i);
            }
          } else if (isShipResponse(itemData)) {
            Object.assign(r, { status: "created", response: itemData, labelsAvailable: true });
          } else {
            r.lastError = new InvalidResponseError("malformed batch item; it may have been created", 200, requestId);
            pending.push(i);
          }
        });
      }
      if (pending.length > 0) {
        const finals = await this.#reconcile(
          pending.map((i) => targets[i] as Target),
          policy,
          signal,
        );
        pending.forEach((index, j) => applyReconciliation(results[index] as ShipResult, finals[j] ?? null));
      }
    } catch (err) {
      if (signal?.aborted && !(err instanceof ApiError)) return results; // pending items stay unknown_outcome
      throw err;
    }
    return results;
  }

  #policy(overrides: Partial<ShipPolicy> | undefined): ShipPolicy {
    const policy = { ...DEFAULT_SHIP_POLICY, ...overrides };
    if (!policy.reconcileDelaysMs.every((d) => Number.isFinite(d) && d >= 0)) {
      throw new ConfigurationError("policy.reconcileDelaysMs must be non-negative numbers");
    }
    if (!Number.isInteger(policy.maxResubmits) || policy.maxResubmits < 0) {
      throw new ConfigurationError("policy.maxResubmits must be >= 0");
    }
    return policy;
  }

  #target(shipment: JsonObject, reference: string): Target {
    if (!isObject(shipment)) throw new ConfigurationError("shipment must be an object");
    if (typeof reference !== "string" || reference.trim() === "") throw new ConfigurationError("reference is required");
    const type = shipment["type"];
    const carrier = shipment["carrier"];
    const account = shipment["shipping_account"];
    return {
      reference,
      shipmentType: typeof type === "string" && type.toLowerCase() === "return" ? "return" : "outbound",
      carrier: typeof carrier === "string" && carrier !== "" ? carrier : undefined,
      shippingAccountId: isIdLike(account) ? String(account) : undefined,
    };
  }

  #shipBody(shipment: JsonObject, reference: string, referenceType: string): JsonObject {
    if (typeof referenceType !== "string" || referenceType.trim() === "") {
      throw new ConfigurationError("referenceType is required");
    }
    const existing = shipment["references"];
    const others = Array.isArray(existing) ? existing.filter((r) => !(isObject(r) && r["value"] === reference)) : [];
    const body = { shipment: { ...shipment, references: [{ type: referenceType, value: reference }, ...others] } };
    const withTest = this.#withTestMode("POST", "/ship", body);
    if (!isObject(withTest)) throw new ConfigurationError("invalid shipment body");
    return withTest;
  }

  #lookup(target: Target, policy: ShipPolicy, signal: AbortSignal | undefined): Promise<LookupResult> {
    return this.findShipmentsByReference(target.reference, {
      shipmentType: target.shipmentType,
      maxPages: policy.lookupMaxPages,
      ...(target.carrier !== undefined ? { carrier: target.carrier } : {}),
      ...(target.shippingAccountId !== undefined ? { shippingAccountId: target.shippingAccountId } : {}),
      ...(signal ? { signal } : {}),
    });
  }

  /** POST /ship once. Definite request errors are thrown; everything else is an unknown outcome. */
  async #postShip(body: JsonObject, signal: AbortSignal | undefined): Promise<PostOutcome> {
    try {
      const { data, requestId } = await this.#call("POST", "/ship", "non_idempotent", this.#timeouts.slowMs, {
        body,
        signal,
      });
      if (isShipResponse(data)) return { kind: "created", response: data, requestId };
      const error = new InvalidResponseError(
        "malformed /ship success response; it may have been created",
        200,
        requestId,
      );
      return { kind: "unknown", error, requestId };
    } catch (err) {
      if (!(err instanceof ZenkraftError)) throw err;
      if (DEFINITE_CATEGORIES.has(err.category)) throw err;
      const requestId = "requestId" in err && typeof err.requestId === "string" ? err.requestId : null;
      return { kind: "unknown", error: err, requestId };
    }
  }

  /** Look up each target at policy.reconcileDelaysMs until found/multiple or the deadline. Returns final lookups. */
  async #reconcile(
    targets: readonly Target[],
    policy: ShipPolicy,
    signal: AbortSignal | undefined,
  ): Promise<(LookupResult | null)[]> {
    const finals: (LookupResult | null)[] = targets.map(() => null);
    const started = this.#clock();
    for (const delay of policy.reconcileDelaysMs) {
      const openIdx = finals
        .map((f, i) => (f?.status === "found" || f?.status === "multiple" ? -1 : i))
        .filter((i) => i >= 0);
      if (openIdx.length === 0) break;
      if (this.#clock() - started + delay > policy.reconcileDeadlineMs) break;
      await this.#sleep(delay, signal);
      for (const i of openIdx) finals[i] = await this.#lookup(targets[i] as Target, policy, signal);
    }
    return finals;
  }
}

function emptyResult(reference: string, status: ShipStatus): ShipResult {
  return {
    status,
    reference,
    response: null,
    shipment: null,
    matches: [],
    labelsAvailable: false,
    attempts: 0,
    lastError: null,
    error: null,
    requestId: null,
  };
}

function applyReconciliation(result: ShipResult, final: LookupResult | null): void {
  if (final?.status === "found") {
    Object.assign(result, { status: "recovered", shipment: final.shipment, matches: final.matches });
  } else if (final?.status === "multiple") {
    Object.assign(result, { status: "requires_reconciliation", matches: final.matches });
  } else {
    result.status = "unknown_outcome";
    result.matches = final?.matches ?? [];
    if (final?.error) result.lastError = final.error;
  }
}

/** Whether `err` may be retried for an operation of `kind`. */
export function isRetryable(err: ZenkraftError, kind: OperationKind): boolean {
  if (kind === OperationKind.NON_IDEMPOTENT) return false;
  const category = err.category;
  return (
    category === "transport" ||
    category === "infrastructure" ||
    category === "carrier_temporary" ||
    (category === "carrier_throttling" && kind !== OperationKind.ASYNC)
  );
}

function errorName(err: unknown): string {
  return err instanceof Error ? err.name : "unknown error";
}

// ---------------------------------------------------------------------------------------------------------------------
// Labels
// ---------------------------------------------------------------------------------------------------------------------

const LABEL_EXTENSIONS: Readonly<Record<string, string>> = {
  PDF: "pdf",
  PNG: "png",
  GIF: "gif",
  JPG: "jpg",
  JPEG: "jpg",
  ZPL: "zpl",
  ZPLII: "zpl",
  ZPL2: "zpl",
  EPL: "epl",
  EPL2: "epl",
};

const BASE64 = /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/;
const SAFE_STEM = /^[A-Za-z0-9._-]{1,100}$/;

/**
 * Decode a base64 label (from include_base64_label: true) and write it to `directory/filenameStem.<ext>`.
 * Refuses URLs (use downloadLabel), unknown label types, unsafe names, and existing files (no overwrite).
 */
export async function saveLabel(
  packageOrBase64: string | JsonObject,
  directory: string,
  filenameStem: string,
  labelType: string,
): Promise<string> {
  const extension = LABEL_EXTENSIONS[String(labelType).toUpperCase()];
  if (extension === undefined) throw new ConfigurationError("unsupported label type; handle it explicitly");
  if (!SAFE_STEM.test(filenameStem) || filenameStem.includes("..")) {
    throw new ConfigurationError("filenameStem must match [A-Za-z0-9._-]{1,100} and must not contain '..'");
  }
  const raw = typeof packageOrBase64 === "string" ? packageOrBase64 : packageOrBase64["label"];
  if (typeof raw !== "string" || raw === "") throw new InvalidResponseError("label is missing");
  if (/^https?:\/\//i.test(raw)) throw new ConfigurationError("label is a URL; use downloadLabel()");
  if (raw.length % 4 !== 0 || !BASE64.test(raw)) throw new InvalidResponseError("label is not valid base64");
  const bytes = Buffer.from(raw, "base64");
  if (bytes.length === 0) throw new InvalidResponseError("label is empty");

  const root = nodePath.resolve(directory);
  const target = nodePath.resolve(root, `${filenameStem}.${extension}`);
  const relative = nodePath.relative(root, target);
  if (
    relative === "" ||
    relative.startsWith("..") ||
    nodePath.isAbsolute(relative) ||
    relative.includes(nodePath.sep)
  ) {
    throw new ConfigurationError("label path escapes the target directory");
  }
  await mkdir(root, { recursive: true });
  const handle = await open(target, "wx"); // exclusive create: never overwrite an existing label
  try {
    await handle.writeFile(bytes);
  } finally {
    await handle.close();
  }
  return target;
}

export interface DownloadLabelOptions extends CallOptions {
  maxBytes?: number;
  timeoutMs?: number;
  /** Allowed hosts. Default for the standalone function: both region API hosts; client.downloadLabel uses its own. */
  allowedHosts?: readonly string[];
  fetch?: typeof fetch;
}

/**
 * Download a label URL (packages[].label without include_base64_label). Label URLs need no auth and are secret
 * links: this never sends zkkey, accepts only https on the allowed hosts, refuses redirects, and stops at maxBytes.
 */
export async function downloadLabel(url: string, options: DownloadLabelOptions = {}): Promise<Buffer> {
  const maxBytes = options.maxBytes ?? 10 * 1024 * 1024;
  const timeoutMs = options.timeoutMs ?? 30_000;
  const allowed = options.allowedHosts ?? Object.values(BASE_URLS).map((u) => new URL(u).host);
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    throw new ConfigurationError("label URL is not a valid URL");
  }
  if (parsed.protocol !== "https:") throw new ConfigurationError("label URL must use https");
  if (!allowed.includes(parsed.host) || parsed.username !== "" || parsed.password !== "") {
    throw new ConfigurationError("label URL host is not allowed");
  }
  const timeoutSignal = AbortSignal.timeout(timeoutMs);
  const controller = new AbortController();
  const signals = [timeoutSignal, controller.signal, ...(options.signal ? [options.signal] : [])];
  const signal = AbortSignal.any(signals);
  const fetchFn = options.fetch ?? globalThis.fetch;
  let response: Response;
  try {
    response = await fetchFn(parsed, { method: "GET", redirect: "manual", signal, headers: { Accept: "*/*" } });
  } catch (err) {
    if (options.signal?.aborted) throw abortReason(options.signal);
    throw new TransportError(`label download failed (${errorName(err)})`, null, { cause: err });
  }
  const status = response.status;
  if (response.type === "opaqueredirect" || (status >= 300 && status < 400)) {
    await response.body?.cancel().catch(() => undefined);
    throw new InvalidResponseError("label download redirected", status);
  }
  if (status < 200 || status >= 300) {
    await response.body?.cancel().catch(() => undefined);
    throw new InvalidResponseError("label download failed (expired or unknown label?)", status);
  }
  const declared = Number(response.headers.get("content-length"));
  if (Number.isFinite(declared) && declared > maxBytes) {
    controller.abort();
    await response.body?.cancel().catch(() => undefined);
    throw new InvalidResponseError(`label exceeds ${maxBytes} bytes`, status);
  }
  if (!response.body) throw new InvalidResponseError("label response has no body", status);
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      total += value.byteLength;
      if (total > maxBytes) {
        controller.abort();
        await reader.cancel().catch(() => undefined);
        throw new InvalidResponseError(`label exceeds ${maxBytes} bytes`, status);
      }
      chunks.push(value);
    }
  } catch (err) {
    if (err instanceof ZenkraftError) throw err;
    if (options.signal?.aborted) throw abortReason(options.signal);
    throw new TransportError(`label download failed while reading (${errorName(err)})`, null, { cause: err });
  }
  if (total === 0) throw new InvalidResponseError("label is empty", status);
  return Buffer.concat(chunks);
}

// ---------------------------------------------------------------------------------------------------------------------
// Webhooks
// ---------------------------------------------------------------------------------------------------------------------

function toBytes(rawBody: Uint8Array | string): Buffer {
  return typeof rawBody === "string" ? Buffer.from(rawBody, "utf8") : Buffer.from(rawBody);
}

/**
 * Check X-Zenkraft-Hmac-SHA256 = base64(HMAC-SHA256(api key, raw body)) in constant time.
 * Use the raw request bytes (before any JSON parsing). Never throws.
 */
export function verifySignature(
  rawBody: Uint8Array | string,
  header: string | null | undefined,
  apiKey: string,
): boolean {
  try {
    if (typeof header !== "string" || header === "" || typeof apiKey !== "string" || apiKey === "") return false;
    if (!/^[\x20-\x7e]+$/.test(header)) return false;
    const expected = Buffer.from(createHmac("sha256", apiKey).update(toBytes(rawBody)).digest("base64"), "ascii");
    const given = Buffer.from(header, "ascii");
    return given.length === expected.length && timingSafeEqual(given, expected);
  } catch {
    return false;
  }
}

/** verifySignature against several keys (API key rotation: old and new key during the switch). */
export function verifySignatureAny(
  rawBody: Uint8Array | string,
  header: string | null | undefined,
  apiKeys: readonly string[],
): boolean {
  let ok = false;
  for (const key of apiKeys) ok = verifySignature(rawBody, header, key) || ok; // check every key: no early exit
  return ok;
}

export interface WebhookEvent {
  /** sha256 hex of the raw body: identical redeliveries share it. Use a unique constraint on it. */
  deliveryKey: string;
  webhookId: string | null;
  kind: "tracking" | "return";
  receivedAt: string;
  payload: JsonObject;
}

/** Must persist durably (DB row or queue) before resolving. Treat a duplicate deliveryKey as success. */
export interface WebhookStore {
  save(event: WebhookEvent): Promise<void> | void;
}

export interface WebhookResponse {
  status: number;
  body: string;
}

export type HeaderBag = Headers | Record<string, string | readonly string[] | undefined>;

function getHeader(headers: HeaderBag, name: string): string | null {
  if (headers instanceof Headers) return headers.get(name);
  const wanted = name.toLowerCase();
  for (const [k, v] of Object.entries(headers)) {
    if (k.toLowerCase() !== wanted || v === undefined) continue;
    return typeof v === "string" ? v : (v[0] ?? null);
  }
  return null;
}

export function webhookKind(payload: JsonObject): "tracking" | "return" {
  const looksLikeReturn = "return_lines" in payload || "return_method" in payload;
  return looksLikeReturn && !("tracking_stage" in payload) ? "return" : "tracking";
}

function sha256Hex(text: string | Buffer): string {
  return createHash("sha256").update(text).digest("hex");
}

function field(value: unknown): string {
  return value === undefined || value === null ? "" : String(value);
}

/**
 * Keys for idempotent upserts of tracking history: one per checkpoint,
 * sha256(carrier|tracking_number|is_return|time|status_code|tracking_stage|description).
 * Return events give one key from return id + shipment.status + shipment.tracking_number.
 */
export function checkpointKeys(payload: JsonObject): string[] {
  if (webhookKind(payload) === "return") {
    const shipment = isObject(payload["shipment"]) ? payload["shipment"] : {};
    return [sha256Hex([field(payload["id"]), field(shipment["status"]), field(shipment["tracking_number"])].join("|"))];
  }
  const checkpoints = payload["checkpoints"];
  if (!Array.isArray(checkpoints)) return [];
  return checkpoints
    .filter(isObject)
    .map((cp) =>
      sha256Hex(
        [
          field(payload["carrier"]),
          field(payload["tracking_number"]),
          field(payload["is_return"]),
          field(cp["time"]),
          field(cp["status_code"]),
          field(cp["tracking_stage"]),
          field(cp["description"]),
        ].join("|"),
      ),
    );
}

/**
 * Framework-agnostic webhook endpoint: 413 over the size limit, 401 bad or missing signature, 400 invalid JSON
 * or not an object, 500 if store.save throws (Zenkraft retries), 200 once stored. Ack fast; process async.
 */
export async function handleWebhook(
  rawBody: Uint8Array | string,
  headers: HeaderBag,
  store: WebhookStore,
  apiKeys: string | readonly string[],
  options: { maxBodyBytes?: number; now?: () => Date } = {},
): Promise<WebhookResponse> {
  const keys = typeof apiKeys === "string" ? [apiKeys] : apiKeys;
  if (keys.length === 0 || keys.some((k) => typeof k !== "string" || k.trim() === "")) {
    throw new ConfigurationError("handleWebhook needs at least one non-empty API key");
  }
  const bytes = toBytes(rawBody);
  if (bytes.length > (options.maxBodyBytes ?? 1024 * 1024)) return { status: 413, body: "payload too large" };
  if (!verifySignatureAny(bytes, getHeader(headers, "x-zenkraft-hmac-sha256"), keys)) {
    return { status: 401, body: "invalid signature" };
  }
  let payload: unknown;
  try {
    payload = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
  } catch {
    return { status: 400, body: "invalid JSON" };
  }
  if (!isObject(payload)) return { status: 400, body: "expected a JSON object" };
  const event: WebhookEvent = {
    deliveryKey: sha256Hex(bytes),
    webhookId: getHeader(headers, "x-zenkraft-webhook-id"),
    kind: webhookKind(payload),
    receivedAt: (options.now ?? (() => new Date()))().toISOString(),
    payload,
  };
  try {
    await store.save(event);
  } catch {
    return { status: 500, body: "storage failed" };
  }
  return { status: 200, body: "ok" };
}
````
