import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  ApiError,
  classify,
  InvalidResponseError,
  TransportError,
  ZenkraftClient,
} from "../../plugins/zenkraft-api/skills/zenkraft-api-integration/templates/typescript/zenkraftClient.ts";
import { API_KEY, apiError, installFetch, json, makeClient, text } from "./helpers.ts";

const META = "GET /meta/carrier/ups_rest";

describe("responses and errors", () => {
  it("treats any redirect as an invalid response and does not follow it", async () => {
    const http = installFetch({
      [META]: [() => new Response(null, { status: 302, headers: { location: "https://evil.example" } })],
    });
    const { client } = makeClient();
    const err = await client.carrierMeta("ups_rest").catch((e: unknown) => e);
    assert.ok(err instanceof InvalidResponseError);
    assert.equal(err.status, 302);
    assert.equal(http.calls.length, 1);
  });

  it("sends redirect: manual", async () => {
    let redirect: string | undefined;
    installFetch({ [META]: [json({ services: [] })] });
    const original = globalThis.fetch;
    globalThis.fetch = ((input: string | URL | Request, init?: RequestInit) => {
      redirect = init?.redirect;
      return original(input, init);
    }) as typeof fetch;
    try {
      await makeClient().client.carrierMeta("ups_rest");
    } finally {
      globalThis.fetch = original;
    }
    assert.equal(redirect, "manual");
  });

  it("returns validated data on success and caches meta", async () => {
    const http = installFetch({ [META]: [json({ services: ["ground"] })] });
    const { client } = makeClient();
    assert.deepEqual(await client.carrierMeta("ups_rest"), { services: ["ground"] });
    await client.carrierMeta("ups_rest");
    assert.equal(http.calls.length, 1);
    await client.carrierMeta("ups_rest", { bypassCache: true });
    assert.equal(http.calls.length, 2);
  });

  it("maps a known 400 code with its category and request id", async () => {
    installFetch({
      "POST /rate": [apiError("shipping_account_not_found", "No account", 400, { "x-request-id": "rid-9" })],
    });
    const err = await makeClient()
      .client.rate({ shipping_account: "x" })
      .catch((e: unknown) => e);
    assert.ok(err instanceof ApiError);
    assert.equal(err.code, "shipping_account_not_found");
    assert.equal(err.category, "validation");
    assert.equal(err.status, 400);
    assert.equal(err.requestId, "rid-9");
    assert.equal(err.detail, "carrier said: secret detail");
  });

  it("classifies an unknown code as unclassified and does not retry it", async () => {
    const http = installFetch({ "POST /rate": [apiError("brand_new_code")] });
    const err = await makeClient()
      .client.rate({})
      .catch((e: unknown) => e);
    assert.ok(err instanceof ApiError);
    assert.equal(err.category, "unclassified");
    assert.equal(http.calls.length, 1);
  });

  it("treats a null code as a validation error", async () => {
    installFetch({ "POST /rate": [apiError(null, "Invalid JSON")] });
    const err = await makeClient()
      .client.rate({})
      .catch((e: unknown) => e);
    assert.ok(err instanceof ApiError);
    assert.equal(err.code, null);
    assert.equal(err.category, "validation");
    assert.equal(classify(null, 400), "validation");
    assert.equal(classify("carrier_timeout", 400), "carrier_temporary");
    assert.equal(classify("anything", 503), "infrastructure");
  });

  it("maps an HTML 404 to InvalidResponseError", async () => {
    const http = installFetch({ "GET /nope": [text("<html>Not Found</html>", 404)] });
    const err = await makeClient()
      .client.request("GET", "/nope")
      .catch((e: unknown) => e);
    assert.ok(err instanceof InvalidResponseError);
    assert.equal(err.status, 404);
    assert.equal(err.category, "invalid_response");
    assert.equal(http.calls.length, 1);
  });

  it("maps a JSON 404 with message (unknown carrier meta) to ApiError", async () => {
    installFetch({ "GET /meta/carrier/nope": [json({ message: "Carrier not found" }, 404)] });
    const err = await makeClient()
      .client.carrierMeta("nope")
      .catch((e: unknown) => e);
    assert.ok(err instanceof ApiError);
    assert.equal(err.status, 404);
    assert.equal(err.code, null);
  });

  it("does not retry a 429 from a proxy (not a Zenkraft response)", async () => {
    const http = installFetch({ [META]: [text("Too Many Requests", 429)] });
    const err = await makeClient()
      .client.carrierMeta("ups_rest")
      .catch((e: unknown) => e);
    assert.ok(err instanceof InvalidResponseError);
    assert.equal(err.status, 429);
    assert.equal(http.calls.length, 1);
  });

  for (const status of [500, 502, 503]) {
    it(`retries a ${status} for reads, then succeeds`, async () => {
      const http = installFetch({ [META]: [text("<html>bad gateway</html>", status), json({ ok: true })] });
      const { client, time } = makeClient();
      assert.deepEqual(await client.carrierMeta("ups_rest"), { ok: true });
      assert.equal(http.calls.length, 2);
      assert.deepEqual(time.sleeps, [500]);
    });
  }

  it("gives up after maxAttempts on persistent 5xx", async () => {
    const http = installFetch({ [META]: [apiError("unexpected_exception", "oops", 500)] });
    const err = await makeClient()
      .client.carrierMeta("ups_rest")
      .catch((e: unknown) => e);
    assert.ok(err instanceof ApiError);
    assert.equal(err.category, "infrastructure");
    assert.equal(http.calls.length, 3);
  });

  it("handles a 504 request_timeout without X-Request-ID", async () => {
    installFetch({ [META]: [apiError("request_timeout", "Request timed out", 504, {})] });
    const err = await makeClient({ retry: { maxAttempts: 1 } })
      .client.carrierMeta("ups_rest")
      .catch((e: unknown) => e);
    assert.ok(err instanceof ApiError);
    assert.equal(err.code, "request_timeout");
    assert.equal(err.status, 504);
    assert.equal(err.requestId, null);
    assert.equal(err.category, "infrastructure");
  });

  it("rejects malformed JSON, an empty body, non-JSON and an unexpected structure", async () => {
    for (const reply of [text("{not json"), text(""), text("hello"), json({ unexpected: true })]) {
      installFetch({ "POST /rate": [reply] });
      const err = await makeClient()
        .client.rate({})
        .catch((e: unknown) => e);
      assert.ok(err instanceof InvalidResponseError, String(err));
      assert.equal(err.requestId, "req-1");
    }
  });

  it("wraps a transport error (no response) and retries reads", async () => {
    const http = installFetch({ [META]: [new TypeError("fetch failed"), json({ ok: 1 })] });
    assert.deepEqual(await makeClient().client.carrierMeta("ups_rest"), { ok: 1 });
    assert.equal(http.calls.length, 2);
    installFetch({ [META]: [new TypeError("fetch failed")] });
    const err = await makeClient()
      .client.carrierMeta("ups_rest")
      .catch((e: unknown) => e);
    assert.ok(err instanceof TransportError);
    assert.equal(err.requestId, null);
    assert.ok(!String(err).includes(API_KEY));
  });

  it("reports a body read failure as TransportError with the request id preserved", async () => {
    const broken = () =>
      new Response(
        new ReadableStream({
          start(controller) {
            controller.error(new Error("connection reset"));
          },
        }),
        { status: 200, headers: { "x-request-id": "rid-body" } },
      );
    installFetch({ [META]: [broken] });
    const err = await makeClient({ retry: { maxAttempts: 1 } })
      .client.carrierMeta("ups_rest")
      .catch((e: unknown) => e);
    assert.ok(err instanceof TransportError);
    assert.equal(err.requestId, "rid-body");
  });
});

describe("retry policy per operation kind", () => {
  it("retries rate on carrier_timeout", async () => {
    const http = installFetch({ "POST /rate": [apiError("carrier_timeout"), json({ rates: [{ total_cost: "1" }] })] });
    const rates = await makeClient().client.rate({});
    assert.equal(rates.length, 1);
    assert.equal(http.calls.length, 2);
  });

  it("never retries cancel", async () => {
    for (const reply of [apiError("carrier_timeout"), text("", 502), new TypeError("reset")]) {
      const http = installFetch({ "POST /cancel": [reply] });
      await assert.rejects(makeClient().client.cancel("a", "1Z"));
      assert.equal(http.calls.length, 1);
    }
  });

  it("does not retry validation errors", async () => {
    const http = installFetch({ "POST /rate": [apiError("schema_validation_error")] });
    await assert.rejects(makeClient().client.rate({}), ApiError);
    assert.equal(http.calls.length, 1);
  });

  it("backs off longer on carrier_throttling and honours Retry-After", async () => {
    let http = installFetch({ "POST /rate": [apiError("carrier_throttling"), json({ rates: [] })] });
    let fake = makeClient();
    await fake.client.rate({});
    assert.equal(http.calls.length, 2);
    assert.ok((fake.time.sleeps[0] ?? 0) >= 15_000, `throttle delay ${fake.time.sleeps[0]}`);

    http = installFetch({
      "POST /rate": [apiError("carrier_throttling", "slow down", 400, { "retry-after": "7" }), json({ rates: [] })],
    });
    fake = makeClient();
    await fake.client.rate({});
    assert.deepEqual(fake.time.sleeps, [7000]);

    http = installFetch({ "POST /rate": [apiError("carrier_throttling")] });
    fake = makeClient({ retry: { throttleMaxRetries: 2, maxAttempts: 10 } });
    await assert.rejects(fake.client.rate({}), ApiError);
    assert.equal(http.calls.length, 3);
  });

  it("stops at the overall deadline", async () => {
    const { client, time } = makeClient({ retry: { maxAttempts: 10, deadlineMs: 5_000 } });
    const http = installFetch({
      [META]: [
        () => {
          time.now += 3_000;
          return new Response("", { status: 503 });
        },
      ],
    });
    const err = await client.carrierMeta("ups_rest").catch((e: unknown) => e);
    assert.ok(err instanceof InvalidResponseError);
    assert.equal(err.status, 503);
    assert.equal(http.calls.length, 2);
  });

  it("aborting cancels the backoff sleep and clears its timer", async () => {
    installFetch({ [META]: [text("", 503)] });
    const client = new ZenkraftClient({
      apiKey: "k",
      retry: { baseDelayMs: 60_000, maxDelayMs: 60_000 },
      random: () => 1,
    });
    const controller = new AbortController();
    const started = Date.now();
    setTimeout(() => controller.abort(), 20);
    await assert.rejects(client.carrierMeta("ups_rest", { signal: controller.signal }), { name: "AbortError" });
    assert.ok(Date.now() - started < 2_000);
  });

  it("aborting cancels an in-flight request", async () => {
    installFetch({
      [META]: [
        (call) =>
          new Promise<Response>((_, reject) => {
            call.signal?.addEventListener("abort", () => reject(call.signal?.reason));
          }),
      ],
    });
    const controller = new AbortController();
    setTimeout(() => controller.abort(), 20);
    await assert.rejects(makeClient().client.carrierMeta("ups_rest", { signal: controller.signal }), {
      name: "AbortError",
    });
  });

  it("times out a hanging request as TransportError", async () => {
    installFetch({
      [META]: [
        (call) =>
          new Promise<Response>((_, reject) => {
            call.signal?.addEventListener("abort", () => reject(call.signal?.reason));
          }),
      ],
    });
    const { client } = makeClient({ timeouts: { fastMs: 30 }, retry: { maxAttempts: 1 } });
    const keepAlive = setTimeout(() => undefined, 5_000); // AbortSignal.timeout timers do not keep the loop alive
    const err = await client.carrierMeta("ups_rest").catch((e: unknown) => e);
    clearTimeout(keepAlive);
    assert.ok(err instanceof TransportError);
    assert.match(err.message, /timed out/);
  });
});
